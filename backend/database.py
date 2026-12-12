"""SQLite persistence layer with WAL mode, foreign keys, and atomic lowest-price upserts."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend.scrapers.base import build_maps_url

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")

_DEFAULT_STORES: tuple[tuple[str, str, str, str], ...] = (
    ("carrefour", "Carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", "vtex"),
    ("supernosso", "Supernosso", "https://www.supernosso.com", "vtex"),
    ("atacadao", "Atacadão", "https://www.atacadao.com.br", "vtex"),
    ("apoio", "Apoio Mineiro", "https://www.apoioentrega.com", "vtex"),
)
DEFAULT_STORES = _DEFAULT_STORES

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    adapter_type TEXT NOT NULL DEFAULT 'vtex',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS store_sessions (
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

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    target_query TEXT NOT NULL,
    unit_type TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sku_links (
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

CREATE TABLE IF NOT EXISTS price_history (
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

CREATE INDEX IF NOT EXISTS idx_sku_links_product_id ON sku_links(product_id);
CREATE INDEX IF NOT EXISTS idx_sku_links_product_store ON sku_links(product_id, store_id);
CREATE INDEX IF NOT EXISTS idx_price_history_sku_date ON price_history(sku_link_id, scraped_date DESC);
CREATE INDEX IF NOT EXISTS idx_price_history_sku_stock_date ON price_history(sku_link_id, in_stock, scraped_date);
"""


def get_db_path() -> Path:
    """Resolve SQLite DB path from DB_PATH env var or default XDG data directory."""
    raw = os.environ.get("DB_PATH")
    path = (
        Path(raw).expanduser()
        if raw and raw.strip()
        else Path.home() / ".local" / "share" / "bh-grocery-scout" / "grocery.db"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def local_today(now: datetime | None = None) -> str:
    """Return YYYY-MM-DD in America/Sao_Paulo local time."""
    current = now.astimezone(_SAO_PAULO_TZ) if now is not None else datetime.now(_SAO_PAULO_TZ)
    return current.date().isoformat()


@contextmanager
def get_db(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection configured with WAL, foreign keys, and 5s busy timeout."""
    resolved = Path(db_path) if db_path is not None else get_db_path()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


get_connection = get_db


def init_db(db_path: Path | str | None = None) -> Path:
    """Initialize SQLite schema and seed default Belo Horizonte stores."""
    resolved = Path(db_path) if db_path is not None else get_db_path()
    with get_db(resolved) as conn:
        conn.executescript(_SCHEMA_SQL)
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(price_history)").fetchall()
        }
        if "shipping_estimate" not in existing_cols:
            conn.execute("ALTER TABLE price_history ADD COLUMN shipping_estimate TEXT")
        if "in_store_now" not in existing_cols:
            conn.execute(
                "ALTER TABLE price_history ADD COLUMN in_store_now INTEGER NOT NULL DEFAULT 0 "
                "CHECK (in_store_now IN (0, 1))"
            )
        session_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(store_sessions)").fetchall()
        }
        for col_name, col_type in (
            ("branch_address", "TEXT"),
            ("branch_neighborhood", "TEXT"),
            ("latitude", "REAL"),
            ("longitude", "REAL"),
            ("maps_url", "TEXT"),
        ):
            if col_name not in session_cols:
                conn.execute(f"ALTER TABLE store_sessions ADD COLUMN {col_name} {col_type}")
        conn.executemany(
            """
            INSERT OR IGNORE INTO stores (slug, name, base_url, adapter_type)
            VALUES (?, ?, ?, ?)
            """,
            _DEFAULT_STORES,
        )
    return resolved


def list_stores(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all configured stores ordered by id."""
    rows = conn.execute("SELECT * FROM stores ORDER BY id ASC").fetchall()
    return [dict(row) for row in rows]


def get_store_by_slug(conn: sqlite3.Connection, slug: str) -> dict[str, Any] | None:
    """Return a single store row by slug, or None if not found."""
    row = conn.execute("SELECT * FROM stores WHERE slug = ?", (slug,)).fetchone()
    return dict(row) if row is not None else None


def list_store_sessions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all saved store sessions joined with store metadata."""
    rows = conn.execute(
        """
        SELECT
            ss.*,
            s.slug AS store_slug,
            s.name AS store_name,
            s.base_url AS base_url
        FROM store_sessions ss
        JOIN stores s ON s.id = ss.store_id
        ORDER BY s.id ASC
        """
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["cookies"] = json.loads(item.get("cookies_json") or "{}")
        except ValueError:
            item["cookies"] = {}
        item["maps_url"] = item.get("maps_url") or build_maps_url(
            item.get("latitude"), item.get("longitude")
        )
        result.append(item)
    return result


def upsert_store_session(
    conn: sqlite3.Connection,
    *,
    store_slug: str,
    cep: str,
    pickup_point_id: str | None = None,
    pickup_branch_name: str | None = None,
    branch_address: str | None = None,
    branch_neighborhood: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    maps_url: str | None = None,
    seller_id: str = "1",
    sales_channel: str = "1",
    region_id: str | None = None,
    cookies: dict[str, str] | None = None,
    user_agent: str | None = None,
) -> dict[str, Any]:
    """Create or update the Click & Collect session for a store."""
    store = get_store_by_slug(conn, store_slug)
    if store is None:
        raise ValueError(f"Unknown store slug: {store_slug!r}")
    cookies_json = json.dumps(cookies or {}, sort_keys=True)
    effective_maps_url = (
        maps_url if maps_url is not None else build_maps_url(latitude, longitude)
    )
    conn.execute(
        """
        INSERT INTO store_sessions (
            store_id, cep, pickup_point_id, pickup_branch_name,
            branch_address, branch_neighborhood, latitude, longitude, maps_url,
            seller_id, sales_channel, region_id, cookies_json, user_agent, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(store_id) DO UPDATE SET
            cep = excluded.cep,
            pickup_point_id = excluded.pickup_point_id,
            pickup_branch_name = excluded.pickup_branch_name,
            branch_address = excluded.branch_address,
            branch_neighborhood = excluded.branch_neighborhood,
            latitude = excluded.latitude,
            longitude = excluded.longitude,
            maps_url = excluded.maps_url,
            seller_id = excluded.seller_id,
            sales_channel = excluded.sales_channel,
            region_id = excluded.region_id,
            cookies_json = excluded.cookies_json,
            user_agent = excluded.user_agent,
            updated_at = datetime('now')
        """,
        (
            store["id"],
            cep,
            pickup_point_id,
            pickup_branch_name,
            branch_address,
            branch_neighborhood,
            latitude,
            longitude,
            effective_maps_url,
            seller_id,
            sales_channel,
            region_id,
            cookies_json,
            user_agent,
        ),
    )
    row = conn.execute(
        """
        SELECT ss.*, s.slug AS store_slug, s.name AS store_name, s.base_url AS base_url
        FROM store_sessions ss
        JOIN stores s ON s.id = ss.store_id
        WHERE ss.store_id = ?
        """,
        (store["id"],),
    ).fetchone()
    assert row is not None
    item = dict(row)
    item["cookies"] = cookies or {}
    return item


def create_product(
    conn: sqlite3.Connection,
    *,
    name: str,
    target_query: str,
    unit_type: str | None = None,
) -> dict[str, Any]:
    """Insert a new watchlist product."""
    cursor = conn.execute(
        """
        INSERT INTO products (name, target_query, unit_type)
        VALUES (?, ?, ?)
        """,
        (name, target_query, unit_type),
    )
    row = conn.execute("SELECT * FROM products WHERE id = ?", (cursor.lastrowid,)).fetchone()
    assert row is not None
    return dict(row)


def link_sku(
    conn: sqlite3.Connection,
    *,
    product_id: int,
    store_slug: str,
    sku_id: str,
    title: str,
    seller_id: str = "1",
    public_url: str | None = None,
    measurement_unit: str | None = None,
    unit_multiplier: float = 1.0,
) -> dict[str, Any]:
    """Link a store SKU to a watchlist product (or update metadata on conflict)."""
    store = get_store_by_slug(conn, store_slug)
    if store is None:
        raise ValueError(f"Unknown store slug: {store_slug!r}")
    conn.execute(
        """
        INSERT INTO sku_links (
            product_id, store_id, sku_id, seller_id, title,
            public_url, measurement_unit, unit_multiplier
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(store_id, sku_id) DO UPDATE SET
            product_id = excluded.product_id,
            seller_id = excluded.seller_id,
            title = excluded.title,
            public_url = excluded.public_url,
            measurement_unit = excluded.measurement_unit,
            unit_multiplier = excluded.unit_multiplier
        """,
        (
            product_id,
            store["id"],
            sku_id,
            seller_id,
            title,
            public_url,
            measurement_unit,
            unit_multiplier,
        ),
    )
    row = conn.execute(
        """
        SELECT sl.*, s.slug AS store_slug, s.name AS store_name
        FROM sku_links sl
        JOIN stores s ON s.id = sl.store_id
        WHERE sl.store_id = ? AND sl.sku_id = ?
        """,
        (store["id"], sku_id),
    ).fetchone()
    assert row is not None
    return dict(row)


def upsert_price_history(
    conn: sqlite3.Connection,
    *,
    sku_link_id: int,
    scraped_date: str | None = None,
    in_stock: bool | int,
    shipping_estimate: str | None = None,
    in_store_now: bool | int = False,
    price: float | None = None,
    list_price: float | None = None,
    unit_price: float | None = None,
    unit_type: str | None = None,
    wholesale_price: float | None = None,
    wholesale_min_qty: int | None = None,
) -> None:
    """Atomically upsert daily lowest in-stock price for (sku_link_id, scraped_date)."""
    day = scraped_date or local_today()
    stock_flag = 1 if in_stock else 0
    in_store_flag = 1 if (in_stock and in_store_now) else 0
    est_val = shipping_estimate if in_stock else None
    conn.execute(
        """
        INSERT INTO price_history (
            sku_link_id, scraped_date, in_stock, shipping_estimate, in_store_now,
            price, list_price, unit_price, unit_type, wholesale_price, wholesale_min_qty, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(sku_link_id, scraped_date) DO UPDATE SET
            in_stock = excluded.in_stock,
            shipping_estimate = excluded.shipping_estimate,
            in_store_now = excluded.in_store_now,
            price = excluded.price,
            list_price = excluded.list_price,
            unit_price = excluded.unit_price,
            unit_type = excluded.unit_type,
            wholesale_price = excluded.wholesale_price,
            wholesale_min_qty = excluded.wholesale_min_qty,
            updated_at = datetime('now')
        WHERE excluded.in_stock = 1
          AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)
        """,
        (
            sku_link_id,
            day,
            stock_flag,
            est_val,
            in_store_flag,
            price,
            list_price,
            unit_price,
            unit_type,
            wholesale_price,
            wholesale_min_qty,
        ),
    )


def delete_product(conn: sqlite3.Connection, product_id: int) -> bool:
    """Delete a watchlist product and cascade to sku_links and price_history."""
    cursor = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    return cursor.rowcount > 0


def list_watchlist(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all watchlist products with linked SKUs and their latest price_history quote."""
    products = [
        dict(row)
        for row in conn.execute("SELECT * FROM products ORDER BY id ASC").fetchall()
    ]
    if not products:
        return []

    links = conn.execute(
        """
        SELECT
            sl.*,
            s.slug AS store_slug,
            s.name AS store_name
        FROM sku_links sl
        JOIN stores s ON s.id = sl.store_id
        ORDER BY sl.id ASC
        """
    ).fetchall()

    latest_rows = conn.execute(
        """
        SELECT ph.*
        FROM price_history ph
        INNER JOIN (
            SELECT sku_link_id, MAX(scraped_date) AS max_date
            FROM price_history
            GROUP BY sku_link_id
        ) latest
          ON latest.sku_link_id = ph.sku_link_id
         AND latest.max_date = ph.scraped_date
        """
    ).fetchall()
    latest_by_sku: dict[int, dict[str, Any]] = {
        int(row["sku_link_id"]): dict(row) for row in latest_rows
    }

    links_by_product: dict[int, list[dict[str, Any]]] = {}
    for link in links:
        item = dict(link)
        item["latest_price"] = latest_by_sku.get(int(item["id"]))
        links_by_product.setdefault(int(item["product_id"]), []).append(item)

    for product in products:
        product["sku_links"] = links_by_product.get(int(product["id"]), [])
    return products


def get_product_with_links(conn: sqlite3.Connection, product_id: int) -> dict[str, Any] | None:
    """Return a single watchlist product with linked SKUs and latest price_history quotes."""
    for product in list_watchlist(conn):
        if int(product["id"]) == product_id:
            return product
    return None


def pin_watchlist_sku(
    conn: sqlite3.Connection,
    *,
    product_id: int | None,
    name: str | None,
    target_query: str | None,
    unit_type: str | None,
    sku_data: dict[str, Any],
) -> dict[str, Any]:
    """Pin a store SKU to an existing or newly created product, seeding optional price snapshot."""
    store_slug = str(sku_data["store_slug"]).strip()
    sku_id = str(sku_data["sku_id"]).strip()
    store = get_store_by_slug(conn, store_slug)
    if store is None:
        raise ValueError(f"Unknown store slug: {store_slug!r}")

    resolved_product_id: int
    if product_id is not None:
        row = conn.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None:
            raise ValueError(f"Product {product_id} not found")
        resolved_product_id = int(row["id"])
    else:
        existing_link = conn.execute(
            "SELECT product_id FROM sku_links WHERE store_id = ? AND sku_id = ?",
            (store["id"], sku_id),
        ).fetchone()
        if existing_link is not None:
            resolved_product_id = int(existing_link["product_id"])
        else:
            prod_name = (name or str(sku_data["title"])).strip()
            prod_query = (target_query or name or str(sku_data["title"])).strip()
            inferred_unit = unit_type or sku_data.get("unit_type")
            created = create_product(
                conn,
                name=prod_name,
                target_query=prod_query,
                unit_type=inferred_unit,
            )
            resolved_product_id = int(created["id"])

    linked = link_sku(
        conn,
        product_id=resolved_product_id,
        store_slug=store_slug,
        sku_id=sku_id,
        title=str(sku_data["title"]).strip(),
        seller_id=str(sku_data.get("seller_id") or "1").strip(),
        public_url=sku_data.get("public_url"),
        measurement_unit=sku_data.get("measurement_unit"),
        unit_multiplier=float(sku_data.get("unit_multiplier") or 1.0),
    )

    if sku_data.get("in_stock") is not None:
        upsert_price_history(
            conn,
            sku_link_id=int(linked["id"]),
            scraped_date=sku_data.get("scraped_date"),
            in_stock=bool(sku_data["in_stock"]),
            shipping_estimate=sku_data.get("shipping_estimate"),
            in_store_now=bool(sku_data.get("in_store_now", False)),
            price=sku_data.get("price"),
            list_price=sku_data.get("list_price"),
            unit_price=sku_data.get("unit_price"),
            unit_type=sku_data.get("unit_type"),
            wholesale_price=sku_data.get("wholesale_price"),
            wholesale_min_qty=sku_data.get("wholesale_min_qty"),
        )

    product = get_product_with_links(conn, resolved_product_id)
    assert product is not None
    return product


def get_watchlist_compare(conn: sqlite3.Connection, days: int = 30) -> dict[str, Any]:
    """Return watchlist products with per-store latest offers and rolling N-day low analytics."""
    as_of_date = local_today()
    cutoff = (date.fromisoformat(as_of_date) - timedelta(days=days - 1)).isoformat()

    stores = list_stores(conn)
    products = [
        dict(row)
        for row in conn.execute("SELECT * FROM products ORDER BY id ASC").fetchall()
    ]
    if not products:
        return {
            "as_of_date": as_of_date,
            "window_days": days,
            "stores": stores,
            "products": [],
        }

    links = conn.execute(
        """
        SELECT
            sl.*,
            s.slug AS store_slug,
            s.name AS store_name,
            ss.pickup_branch_name AS pickup_branch_name,
            ss.branch_address AS branch_address,
            ss.branch_neighborhood AS branch_neighborhood,
            ss.latitude AS latitude,
            ss.longitude AS longitude,
            ss.maps_url AS maps_url
        FROM sku_links sl
        JOIN stores s ON s.id = sl.store_id
        LEFT JOIN store_sessions ss ON ss.store_id = sl.store_id
        ORDER BY sl.id ASC
        """
    ).fetchall()

    latest_rows = conn.execute(
        """
        SELECT ph.*
        FROM price_history ph
        INNER JOIN (
            SELECT sku_link_id, MAX(scraped_date) AS max_date
            FROM price_history
            GROUP BY sku_link_id
        ) latest
          ON latest.sku_link_id = ph.sku_link_id
         AND latest.max_date = ph.scraped_date
        """
    ).fetchall()
    latest_by_sku: dict[int, dict[str, Any]] = {
        int(row["sku_link_id"]): dict(row) for row in latest_rows
    }

    min_rows = conn.execute(
        """
        SELECT
            sku_link_id,
            MIN(price) AS min_price,
            MIN(unit_price) AS min_unit_price
        FROM price_history
        WHERE scraped_date >= ?
          AND in_stock = 1
          AND price IS NOT NULL
        GROUP BY sku_link_id
        """,
        (cutoff,),
    ).fetchall()
    mins_by_sku: dict[int, dict[str, Any]] = {
        int(row["sku_link_id"]): dict(row) for row in min_rows
    }

    offers_by_product: dict[int, list[dict[str, Any]]] = {}
    for link in links:
        sku_link_id = int(link["id"])
        latest = latest_by_sku.get(sku_link_id)
        mins = mins_by_sku.get(sku_link_id) or {}
        min_30d_price = mins.get("min_price")
        min_30d_unit_price = mins.get("min_unit_price")

        in_stock = bool(latest and latest["in_stock"])
        price = latest["price"] if latest is not None else None
        is_30d_low = bool(
            in_stock
            and price is not None
            and min_30d_price is not None
            and price <= min_30d_price
        )
        delta_pct = (
            round(((price - min_30d_price) / min_30d_price) * 100.0, 2)
            if (min_30d_price is not None and min_30d_price > 0 and price is not None)
            else None
        )

        offer = {
            "sku_link_id": sku_link_id,
            "store_slug": link["store_slug"],
            "store_name": link["store_name"],
            "sku_id": link["sku_id"],
            "title": link["title"],
            "public_url": link["public_url"],
            "pickup_branch_name": link["pickup_branch_name"],
            "branch_address": link["branch_address"],
            "branch_neighborhood": link["branch_neighborhood"],
            "latitude": link["latitude"],
            "longitude": link["longitude"],
            "maps_url": link["maps_url"]
            or build_maps_url(link["latitude"], link["longitude"]),
            "latest_scraped_date": latest["scraped_date"] if latest is not None else None,
            "in_stock": in_stock,
            "shipping_estimate": latest["shipping_estimate"] if latest is not None else None,
            "in_store_now": bool(latest["in_store_now"]) if latest is not None else False,
            "price": price,
            "list_price": latest["list_price"] if latest is not None else None,
            "unit_price": latest["unit_price"] if latest is not None else None,
            "unit_type": latest["unit_type"] if latest is not None else None,
            "wholesale_price": latest["wholesale_price"] if latest is not None else None,
            "wholesale_min_qty": latest["wholesale_min_qty"] if latest is not None else None,
            "min_30d_price": min_30d_price,
            "min_30d_unit_price": min_30d_unit_price,
            "is_30d_low": is_30d_low,
            "delta_from_30d_low_pct": delta_pct,
            "is_cheapest_offer": False,
        }
        offers_by_product.setdefault(int(link["product_id"]), []).append(offer)

    compare_products: list[dict[str, Any]] = []
    for prod in products:
        pid = int(prod["id"])
        offers = offers_by_product.get(pid, [])
        in_stock_offers = [o for o in offers if o["in_stock"] and o["price"] is not None]

        best_offer: dict[str, Any] | None = None
        if in_stock_offers:
            unit_types = {o["unit_type"] for o in in_stock_offers if o["unit_type"] is not None}
            all_have_unit = (
                all(o["unit_price"] is not None for o in in_stock_offers)
                and len(unit_types) == 1
            )
            if all_have_unit:
                min_metric = min(float(o["unit_price"]) for o in in_stock_offers)
                for o in in_stock_offers:
                    if o["unit_price"] == min_metric:
                        o["is_cheapest_offer"] = True
                        if best_offer is None:
                            best_offer = o
            else:
                min_metric = min(float(o["price"]) for o in in_stock_offers)
                for o in in_stock_offers:
                    if o["price"] == min_metric:
                        o["is_cheapest_offer"] = True
                        if best_offer is None:
                            best_offer = o

        window_mins = [
            float(o["min_30d_price"])
            for o in offers
            if o["min_30d_price"] is not None
        ]
        product_min_30d = min(window_mins) if window_mins else None
        best_price = best_offer["price"] if best_offer is not None else None
        product_is_30d_low = bool(
            best_price is not None
            and product_min_30d is not None
            and best_price <= product_min_30d
        )

        compare_products.append(
            {
                "product_id": pid,
                "name": prod["name"],
                "target_query": prod["target_query"],
                "unit_type": prod["unit_type"],
                "created_at": prod["created_at"],
                "best_store_slug": best_offer["store_slug"] if best_offer is not None else None,
                "best_sku_link_id": best_offer["sku_link_id"] if best_offer is not None else None,
                "best_price": best_price,
                "best_unit_price": best_offer["unit_price"] if best_offer is not None else None,
                "best_unit_type": best_offer["unit_type"] if best_offer is not None else None,
                "product_min_30d_price": product_min_30d,
                "product_is_30d_low": product_is_30d_low,
                "offers": offers,
            }
        )

    return {
        "as_of_date": as_of_date,
        "window_days": days,
        "stores": stores,
        "products": compare_products,
    }


def get_product_history(
    conn: sqlite3.Connection, product_id: int, days: int = 30
) -> dict[str, Any] | None:
    """Return multi-store price history series for a watchlist product over the trailing window."""
    prod = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if prod is None:
        return None

    cutoff = (date.fromisoformat(local_today()) - timedelta(days=days - 1)).isoformat()
    links = conn.execute(
        """
        SELECT sl.*, s.slug AS store_slug, s.name AS store_name
        FROM sku_links sl
        JOIN stores s ON s.id = sl.store_id
        WHERE sl.product_id = ?
        ORDER BY sl.id ASC
        """,
        (product_id,),
    ).fetchall()

    all_dates: set[str] = set()
    series: list[dict[str, Any]] = []
    for link in links:
        sku_link_id = int(link["id"])
        rows = conn.execute(
            """
            SELECT *
            FROM price_history
            WHERE sku_link_id = ? AND scraped_date >= ?
            ORDER BY scraped_date ASC
            """,
            (sku_link_id, cutoff),
        ).fetchall()

        points: list[dict[str, Any]] = []
        in_stock_prices: list[float] = []
        in_stock_unit_prices: list[float] = []
        for row in rows:
            in_stock = bool(row["in_stock"])
            price = row["price"] if in_stock else None
            unit_price = row["unit_price"] if in_stock else None
            if in_stock and price is not None:
                in_stock_prices.append(float(price))
            if in_stock and unit_price is not None:
                in_stock_unit_prices.append(float(unit_price))
            all_dates.add(str(row["scraped_date"]))
            points.append(
                {
                    "scraped_date": row["scraped_date"],
                    "in_stock": in_stock,
                    "price": price,
                    "list_price": row["list_price"] if in_stock else None,
                    "unit_price": unit_price,
                    "unit_type": row["unit_type"],
                    "wholesale_price": row["wholesale_price"] if in_stock else None,
                    "wholesale_min_qty": row["wholesale_min_qty"] if in_stock else None,
                    "shipping_estimate": row["shipping_estimate"] if in_stock else None,
                    "in_store_now": bool(row["in_store_now"]) if in_stock else False,
                }
            )

        series.append(
            {
                "sku_link_id": sku_link_id,
                "store_slug": link["store_slug"],
                "store_name": link["store_name"],
                "sku_id": link["sku_id"],
                "title": link["title"],
                "min_price": min(in_stock_prices) if in_stock_prices else None,
                "min_unit_price": min(in_stock_unit_prices) if in_stock_unit_prices else None,
                "points": points,
            }
        )

    return {
        "product_id": int(prod["id"]),
        "name": prod["name"],
        "target_query": prod["target_query"],
        "unit_type": prod["unit_type"],
        "days": days,
        "dates": sorted(all_dates),
        "series": series,
    }


def list_active_sku_links(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all linked SKUs joined with store metadata for scheduled scraping."""
    rows = conn.execute(
        """
        SELECT
            sl.*,
            s.slug AS store_slug,
            s.name AS store_name,
            s.base_url AS base_url
        FROM sku_links sl
        JOIN stores s ON s.id = sl.store_id
        ORDER BY s.id ASC, sl.id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]
