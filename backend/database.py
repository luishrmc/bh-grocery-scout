"""SQLite persistence layer with WAL mode, foreign keys, and atomic lowest-price upserts."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")

_DEFAULT_STORES: tuple[tuple[str, str, str, str], ...] = (
    ("carrefour", "Carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", "vtex"),
    ("supernosso", "Supernosso", "https://www.supernosso.com", "vtex"),
)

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
CREATE INDEX IF NOT EXISTS idx_price_history_sku_date ON price_history(sku_link_id, scraped_date DESC);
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
        result.append(item)
    return result


def upsert_store_session(
    conn: sqlite3.Connection,
    *,
    store_slug: str,
    cep: str,
    pickup_point_id: str | None = None,
    pickup_branch_name: str | None = None,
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
    conn.execute(
        """
        INSERT INTO store_sessions (
            store_id, cep, pickup_point_id, pickup_branch_name,
            seller_id, sales_channel, region_id, cookies_json, user_agent, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(store_id) DO UPDATE SET
            cep = excluded.cep,
            pickup_point_id = excluded.pickup_point_id,
            pickup_branch_name = excluded.pickup_branch_name,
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
    conn.execute(
        """
        INSERT INTO price_history (
            sku_link_id, scraped_date, in_stock, price, list_price,
            unit_price, unit_type, wholesale_price, wholesale_min_qty, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(sku_link_id, scraped_date) DO UPDATE SET
            in_stock = excluded.in_stock,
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
