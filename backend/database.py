"""SQLite persistence layer with WAL mode, foreign keys, and atomic lowest-price upserts."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend.models import (
    DEFAULT_HOME_ADDRESS,
    DEFAULT_HOME_CEP,
    DEFAULT_HOME_LAT,
    DEFAULT_HOME_LNG,
    DEFAULT_TRANSPORT_COST_PER_KM,
)
from backend.scrapers.base import build_maps_url, extract_pack_units, normalize_unit_price

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")

_DEFAULT_STORES: tuple[tuple[str, str, str, str], ...] = (
    ("carrefour", "Carrefour", "https://carrefourbrfood.vtexcommercestable.com.br", "vtex"),
    ("supernosso", "Supernosso", "https://www.supernosso.com", "vtex"),
    ("atacadao", "Atacadão", "https://www.atacadao.com.br", "vtex"),
    ("apoio", "Apoio Mineiro", "https://www.apoioentrega.com", "vtex"),
)
DEFAULT_STORES = _DEFAULT_STORES
DEFAULT_GROCERY_CATEGORY = "Mercearia & Grãos"


class DuplicateSlugError(ValueError):
    """Raised when an explicit manual store slug already exists."""

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    adapter_type TEXT NOT NULL DEFAULT 'vtex',
    source_type TEXT NOT NULL DEFAULT 'vtex' CHECK (source_type IN ('vtex', 'manual')),
    min_order_pickup REAL NOT NULL DEFAULT 0.0,
    min_order_delivery REAL NOT NULL DEFAULT 0.0,
    base_delivery_fee REAL,
    free_delivery_above REAL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS user_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    home_address TEXT NOT NULL,
    cep TEXT NOT NULL,
    home_lat REAL NOT NULL,
    home_lng REAL NOT NULL,
    transport_cost_per_km REAL NOT NULL DEFAULT 1.20,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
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
    category TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS grocery_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Mercearia & Grãos',
    quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 1 AND quantity <= 99),
    product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
    checked INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0, 1)),
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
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
CREATE INDEX IF NOT EXISTS idx_grocery_list_category ON grocery_list(category, checked, id);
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
        product_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(products)").fetchall()
        }
        if "category" not in product_cols:
            conn.execute("ALTER TABLE products ADD COLUMN category TEXT")
        store_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(stores)").fetchall()
        }
        if "source_type" not in store_cols:
            conn.execute(
                "ALTER TABLE stores ADD COLUMN source_type TEXT NOT NULL DEFAULT 'vtex' "
                "CHECK (source_type IN ('vtex', 'manual'))"
            )
        had_min_order_delivery = "min_order_delivery" in store_cols
        for col_name, col_ddl in (
            ("min_order_pickup", "REAL NOT NULL DEFAULT 0.0"),
            ("min_order_delivery", "REAL NOT NULL DEFAULT 0.0"),
            ("base_delivery_fee", "REAL"),
            ("free_delivery_above", "REAL"),
        ):
            if col_name not in store_cols:
                conn.execute(f"ALTER TABLE stores ADD COLUMN {col_name} {col_ddl}")
        if not had_min_order_delivery:
            conn.execute(
                "UPDATE stores SET min_order_delivery = 250.0 "
                "WHERE slug = 'atacadao' AND min_order_delivery = 0.0"
            )

        settings_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(user_settings)").fetchall()
        }
        if "transport_cost_per_km" not in settings_cols:
            conn.execute(
                "ALTER TABLE user_settings "
                f"ADD COLUMN transport_cost_per_km REAL NOT NULL DEFAULT {DEFAULT_TRANSPORT_COST_PER_KM}"
            )

        conn.execute(
            """
            INSERT OR IGNORE INTO user_settings (
                id, home_address, cep, home_lat, home_lng, transport_cost_per_km
            )
            VALUES (1, ?, ?, ?, ?, ?)
            """,
            (
                DEFAULT_HOME_ADDRESS,
                DEFAULT_HOME_CEP,
                DEFAULT_HOME_LAT,
                DEFAULT_HOME_LNG,
                DEFAULT_TRANSPORT_COST_PER_KM,
            ),
        )
        conn.execute(
            """
            UPDATE user_settings
            SET home_lat = ?, home_lng = ?, updated_at = datetime('now')
            WHERE id = 1
              AND home_address = ?
              AND ABS(home_lat - (-19.8659)) < 1e-6
              AND ABS(home_lng - (-43.9721)) < 1e-6
            """,
            (DEFAULT_HOME_LAT, DEFAULT_HOME_LNG, DEFAULT_HOME_ADDRESS),
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO stores (slug, name, base_url, adapter_type, min_order_delivery)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (slug, name, base_url, adapter_type, 250.0 if slug == "atacadao" else 0.0)
                for slug, name, base_url, adapter_type in _DEFAULT_STORES
            ],
        )
    return resolved


def get_user_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return the singleton home origin settings row (id = 1)."""
    row = conn.execute("SELECT * FROM user_settings WHERE id = 1").fetchone()
    if row is None:
        conn.execute(
            """
            INSERT OR IGNORE INTO user_settings (
                id, home_address, cep, home_lat, home_lng, transport_cost_per_km
            )
            VALUES (1, ?, ?, ?, ?, ?)
            """,
            (
                DEFAULT_HOME_ADDRESS,
                DEFAULT_HOME_CEP,
                DEFAULT_HOME_LAT,
                DEFAULT_HOME_LNG,
                DEFAULT_TRANSPORT_COST_PER_KM,
            ),
        )
        conn.execute(
            """
            UPDATE user_settings
            SET home_lat = ?, home_lng = ?, updated_at = datetime('now')
            WHERE id = 1
              AND home_address = ?
              AND ABS(home_lat - (-19.8659)) < 1e-6
              AND ABS(home_lng - (-43.9721)) < 1e-6
            """,
            (DEFAULT_HOME_LAT, DEFAULT_HOME_LNG, DEFAULT_HOME_ADDRESS),
        )
        row = conn.execute("SELECT * FROM user_settings WHERE id = 1").fetchone()
    assert row is not None
    return dict(row)


def upsert_user_settings(
    conn: sqlite3.Connection,
    *,
    home_address: str,
    cep: str,
    home_lat: float,
    home_lng: float,
    transport_cost_per_km: float | None = None,
) -> dict[str, Any]:
    """Create or update the singleton home origin settings row (id = 1)."""
    if transport_cost_per_km is None:
        existing = conn.execute(
            "SELECT transport_cost_per_km FROM user_settings WHERE id = 1"
        ).fetchone()
        resolved_cost = (
            float(existing["transport_cost_per_km"])
            if existing is not None and existing["transport_cost_per_km"] is not None
            else DEFAULT_TRANSPORT_COST_PER_KM
        )
    else:
        resolved_cost = float(transport_cost_per_km)

    conn.execute(
        """
        INSERT INTO user_settings (
            id, home_address, cep, home_lat, home_lng, transport_cost_per_km, updated_at
        )
        VALUES (1, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(id) DO UPDATE SET
            home_address = excluded.home_address,
            cep = excluded.cep,
            home_lat = excluded.home_lat,
            home_lng = excluded.home_lng,
            transport_cost_per_km = excluded.transport_cost_per_km,
            updated_at = datetime('now')
        """,
        (home_address, cep, home_lat, home_lng, resolved_cost),
    )
    return get_user_settings(conn)


def list_stores(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all configured stores ordered by id."""
    rows = conn.execute("SELECT * FROM stores ORDER BY id ASC").fetchall()
    return [dict(row) for row in rows]


def get_store_by_slug(conn: sqlite3.Connection, slug: str) -> dict[str, Any] | None:
    """Return a single store row by slug, or None if not found."""
    row = conn.execute("SELECT * FROM stores WHERE slug = ?", (slug,)).fetchone()
    return dict(row) if row is not None else None


def update_store_rules(
    conn: sqlite3.Connection,
    store_slug: str,
    *,
    fields_set: set[str],
    min_order_pickup: float | None = None,
    min_order_delivery: float | None = None,
    base_delivery_fee: float | None = None,
    free_delivery_above: float | None = None,
) -> dict[str, Any] | None:
    """Partially update store minimum-order and delivery fee rules."""
    if get_store_by_slug(conn, store_slug) is None:
        return None
    updates: list[str] = []
    params: list[Any] = []
    field_values: dict[str, float | None] = {
        "min_order_pickup": min_order_pickup,
        "min_order_delivery": min_order_delivery,
        "base_delivery_fee": base_delivery_fee,
        "free_delivery_above": free_delivery_above,
    }
    for col in ("min_order_pickup", "min_order_delivery", "base_delivery_fee", "free_delivery_above"):
        if col not in fields_set:
            continue
        val = field_values[col]
        if col in ("min_order_pickup", "min_order_delivery") and val is None:
            raise ValueError(f"Field '{col}' cannot be null")
        updates.append(f"{col} = ?")
        params.append(float(val) if val is not None else None)
    if updates:
        params.append(store_slug)
        conn.execute(f"UPDATE stores SET {', '.join(updates)} WHERE slug = ?", params)
    return get_store_by_slug(conn, store_slug)


def list_store_sessions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all saved store sessions joined with store metadata."""
    rows = conn.execute(
        """
        SELECT
            ss.*,
            s.slug AS store_slug,
            s.name AS store_name,
            s.base_url AS base_url,
            s.source_type AS source_type,
            s.min_order_pickup AS min_order_pickup,
            s.min_order_delivery AS min_order_delivery,
            s.base_delivery_fee AS base_delivery_fee,
            s.free_delivery_above AS free_delivery_above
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
        SELECT
            ss.*,
            s.slug AS store_slug,
            s.name AS store_name,
            s.base_url AS base_url,
            s.source_type AS source_type,
            s.min_order_pickup AS min_order_pickup,
            s.min_order_delivery AS min_order_delivery,
            s.base_delivery_fee AS base_delivery_fee,
            s.free_delivery_above AS free_delivery_above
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
    category: str | None = None,
) -> dict[str, Any]:
    """Insert a new watchlist product."""
    cursor = conn.execute(
        """
        INSERT INTO products (name, target_query, unit_type, category)
        VALUES (?, ?, ?, ?)
        """,
        (name, target_query, unit_type, category),
    )
    row = conn.execute("SELECT * FROM products WHERE id = ?", (cursor.lastrowid,)).fetchone()
    assert row is not None
    return dict(row)


def update_product(
    conn: sqlite3.Connection,
    product_id: int,
    *,
    fields_set: set[str],
    name: str | None = None,
    target_query: str | None = None,
    unit_type: str | None = None,
    category: str | None = None,
) -> dict[str, Any] | None:
    """Partially update a watchlist product and return the updated record with links."""
    existing = conn.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
    if existing is None:
        return None

    updates: list[str] = []
    params: list[Any] = []
    for field, value in (
        ("name", name),
        ("target_query", target_query),
        ("unit_type", unit_type),
        ("category", category),
    ):
        if field in fields_set:
            updates.append(f"{field} = ?")
            params.append(value)

    if updates:
        params.append(product_id)
        conn.execute(
            f"UPDATE products SET {', '.join(updates)} WHERE id = ?",
            params,
        )
    return get_product_with_links(conn, product_id)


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
        SELECT sl.*, s.slug AS store_slug, s.name AS store_name, s.source_type AS source_type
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
    force_overwrite: bool = False,
) -> None:
    """Atomically upsert daily lowest in-stock price for (sku_link_id, scraped_date)."""
    day = scraped_date or local_today()
    stock_flag = 1 if in_stock else 0
    in_store_flag = 1 if (in_stock and in_store_now) else 0
    est_val = shipping_estimate if in_stock else None
    where_clause = (
        ""
        if force_overwrite
        else """
        WHERE excluded.in_stock = 1
          AND (price_history.in_stock = 0 OR excluded.price <= price_history.price)
        """
    )
    conn.execute(
        f"""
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
        {where_clause}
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


def create_manual_store(
    conn: sqlite3.Connection,
    *,
    name: str,
    slug: str | None = None,
    branch_name: str | None = None,
    branch_address: str | None = None,
    branch_neighborhood: str | None = None,
    cep: str = DEFAULT_HOME_CEP,
    latitude: float | None = None,
    longitude: float | None = None,
    base_url: str | None = None,
    min_order_pickup: float = 0.0,
    min_order_delivery: float = 0.0,
    base_delivery_fee: float | None = None,
    free_delivery_above: float | None = None,
) -> dict[str, Any]:
    """Create a manual neighborhood market (source_type='manual') and branch session."""
    if slug is not None:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ValueError(
                "Invalid slug format: use lowercase ASCII letters, digits, and single hyphens"
            )
        if get_store_by_slug(conn, slug) is not None:
            raise DuplicateSlugError(f"Store slug {slug!r} already exists")
        resolved_slug = slug
    else:
        decomposed = unicodedata.normalize("NFD", name)
        ascii_text = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
        base_slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
        if not base_slug:
            raise ValueError("Store name must contain alphanumeric characters to derive slug")
        resolved_slug = base_slug
        suffix = 2
        while get_store_by_slug(conn, resolved_slug) is not None:
            resolved_slug = f"{base_slug}-{suffix}"
            suffix += 1

    conn.execute(
        """
        INSERT INTO stores (
            slug, name, base_url, adapter_type, source_type,
            min_order_pickup, min_order_delivery, base_delivery_fee, free_delivery_above
        )
        VALUES (?, ?, ?, 'manual', 'manual', ?, ?, ?, ?)
        """,
        (
            resolved_slug,
            name,
            base_url or "",
            float(min_order_pickup),
            float(min_order_delivery),
            float(base_delivery_fee) if base_delivery_fee is not None else None,
            float(free_delivery_above) if free_delivery_above is not None else None,
        ),
    )
    return upsert_store_session(
        conn,
        store_slug=resolved_slug,
        cep=cep,
        pickup_point_id=f"manual:{resolved_slug}",
        pickup_branch_name=branch_name or name,
        branch_address=branch_address,
        branch_neighborhood=branch_neighborhood,
        latitude=latitude,
        longitude=longitude,
        maps_url=build_maps_url(latitude, longitude),
    )


def log_manual_price(
    conn: sqlite3.Connection,
    *,
    store_slug: str,
    product_id: int | None = None,
    product_name: str | None = None,
    category: str | None = None,
    sku_id: str | None = None,
    title: str | None = None,
    price: float | None = None,
    unit_price: float | None = None,
    unit_type: str | None = None,
    measurement_unit: str | None = None,
    unit_multiplier: float = 1.0,
    wholesale_price: float | None = None,
    wholesale_min_qty: int | None = None,
    in_stock: bool = True,
    scraped_date: str | None = None,
    replace_today: bool = False,
) -> dict[str, Any]:
    """Link/update a manual store SKU and record a daily price snapshot via ADR-003 upsert."""
    store = get_store_by_slug(conn, store_slug)
    if store is None:
        raise LookupError(f"Unknown store slug: {store_slug!r}")
    if store.get("source_type") != "manual":
        raise ValueError(f"Store {store_slug!r} is not a manual store")

    if product_id is not None:
        prod_row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if prod_row is None:
            raise LookupError(f"Product {product_id} not found")
        resolved_product_id = int(prod_row["id"])
        resolved_product_name = str(prod_row["name"])
        resolved_product_unit = prod_row["unit_type"]
        if category is not None and prod_row["category"] is None:
            conn.execute(
                "UPDATE products SET category = ? WHERE id = ? AND category IS NULL",
                (category, resolved_product_id),
            )
    elif product_name:
        created = create_product(
            conn,
            name=product_name,
            target_query=product_name,
            unit_type=unit_type,
            category=category,
        )
        resolved_product_id = int(created["id"])
        resolved_product_name = str(created["name"])
        resolved_product_unit = created.get("unit_type")
    else:
        raise ValueError("Either product_id or product_name is required")

    existing_link: sqlite3.Row | None = None
    if sku_id is None:
        existing_link = conn.execute(
            """
            SELECT * FROM sku_links
            WHERE product_id = ? AND store_id = ?
            ORDER BY id ASC
            LIMIT 1
            """,
            (resolved_product_id, store["id"]),
        ).fetchone()
    else:
        existing_link = conn.execute(
            "SELECT * FROM sku_links WHERE store_id = ? AND sku_id = ?",
            (store["id"], sku_id),
        ).fetchone()

    effective_sku_id = (
        sku_id
        or (str(existing_link["sku_id"]) if existing_link is not None else None)
        or f"manual-{store_slug}-p{resolved_product_id}"
    )
    effective_title = (
        title
        or (str(existing_link["title"]) if existing_link is not None else None)
        or resolved_product_name
    )

    linked = link_sku(
        conn,
        product_id=resolved_product_id,
        store_slug=store_slug,
        sku_id=effective_sku_id,
        title=effective_title,
        seller_id="manual",
        measurement_unit=measurement_unit,
        unit_multiplier=unit_multiplier,
    )

    resolved_unit_price: float | None = unit_price if in_stock else None
    resolved_unit_type: str | None = unit_type
    if in_stock:
        norm = normalize_unit_price(
            price,
            effective_title,
            measurement_unit=measurement_unit,
            unit_multiplier=unit_multiplier,
        )
        if resolved_unit_price is None and norm is not None:
            resolved_unit_price = norm.unit_price
        if resolved_unit_type is None:
            resolved_unit_type = norm.unit_type if norm is not None else resolved_product_unit
    elif resolved_unit_type is None:
        resolved_unit_type = resolved_product_unit

    day = scraped_date or local_today()
    upsert_price_history(
        conn,
        sku_link_id=int(linked["id"]),
        scraped_date=day,
        in_stock=in_stock,
        shipping_estimate=None,
        in_store_now=bool(in_stock),
        price=price if in_stock else None,
        list_price=None,
        unit_price=resolved_unit_price if in_stock else None,
        unit_type=resolved_unit_type,
        wholesale_price=wholesale_price if in_stock else None,
        wholesale_min_qty=wholesale_min_qty if (in_stock and wholesale_price is not None) else None,
        force_overwrite=replace_today,
    )
    product = get_product_with_links(conn, resolved_product_id)
    assert product is not None
    return product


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
            s.name AS store_name,
            s.source_type AS source_type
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
    category: str | None = None,
) -> dict[str, Any]:
    """Pin a store SKU to an existing or newly created product, seeding optional price snapshot."""
    store_slug = str(sku_data["store_slug"]).strip()
    sku_id = str(sku_data["sku_id"]).strip()
    store = get_store_by_slug(conn, store_slug)
    if store is None:
        raise ValueError(f"Unknown store slug: {store_slug!r}")

    resolved_product_id: int
    if product_id is not None:
        row = conn.execute("SELECT id, category FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None:
            raise ValueError(f"Product {product_id} not found")
        resolved_product_id = int(row["id"])
        if category is not None and row["category"] is None:
            conn.execute(
                "UPDATE products SET category = ? WHERE id = ? AND category IS NULL",
                (category, resolved_product_id),
            )
    else:
        existing_link = conn.execute(
            "SELECT product_id FROM sku_links WHERE store_id = ? AND sku_id = ?",
            (store["id"], sku_id),
        ).fetchone()
        if existing_link is not None:
            resolved_product_id = int(existing_link["product_id"])
            if category is not None:
                conn.execute(
                    "UPDATE products SET category = ? WHERE id = ? AND category IS NULL",
                    (category, resolved_product_id),
                )
        else:
            prod_name = (name or str(sku_data["title"])).strip()
            prod_query = (target_query or name or str(sku_data["title"])).strip()
            inferred_unit = unit_type or sku_data.get("unit_type")
            created = create_product(
                conn,
                name=prod_name,
                target_query=prod_query,
                unit_type=inferred_unit,
                category=category,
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


def _detect_pack_size_variance(offers: list[dict[str, Any]]) -> bool:
    """Return True when store offers represent differing pack sizes or multipliers."""
    if len(offers) < 2:
        return False
    parsed_sigs: list[tuple[float, str] | None] = []
    raw_mults: list[float] = []
    for offer in offers:
        raw_mult = float(offer.get("unit_multiplier") or 1.0)
        parsed = extract_pack_units(
            str(offer.get("title") or ""),
            measurement_unit=offer.get("measurement_unit"),
            unit_multiplier=raw_mult,
        )
        parsed_sigs.append((round(parsed[0], 4), parsed[1]) if parsed is not None else None)
        raw_mults.append(round(raw_mult, 4))

    non_null_sigs = {sig for sig in parsed_sigs if sig is not None}
    if len(non_null_sigs) > 1:
        return True
    if all(sig is not None for sig in parsed_sigs) and len(non_null_sigs) == 1:
        return False
    return len(set(raw_mults)) > 1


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
            s.source_type AS source_type,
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

        latest_date_str = latest["scraped_date"] if latest is not None else None
        price_age_days = (
            max(0, (date.fromisoformat(as_of_date) - date.fromisoformat(latest_date_str)).days)
            if latest_date_str
            else None
        )

        offer = {
            "sku_link_id": sku_link_id,
            "store_slug": link["store_slug"],
            "store_name": link["store_name"],
            "source_type": link["source_type"],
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
            "latest_scraped_date": latest_date_str,
            "price_age_days": price_age_days,
            "in_stock": in_stock,
            "shipping_estimate": latest["shipping_estimate"] if latest is not None else None,
            "in_store_now": bool(latest["in_store_now"]) if latest is not None else False,
            "price": price,
            "list_price": latest["list_price"] if latest is not None else None,
            "unit_price": latest["unit_price"] if latest is not None else None,
            "unit_type": latest["unit_type"] if latest is not None else None,
            "wholesale_price": latest["wholesale_price"] if latest is not None else None,
            "wholesale_min_qty": latest["wholesale_min_qty"] if latest is not None else None,
            "measurement_unit": link["measurement_unit"],
            "unit_multiplier": float(link["unit_multiplier"] or 1.0),
            "min_30d_price": min_30d_price,
            "min_30d_unit_price": min_30d_unit_price,
            "is_30d_low": is_30d_low,
            "delta_from_30d_low_pct": delta_pct,
            "is_cheapest_offer": False,
            "is_best_unit_value": False,
        }
        offers_by_product.setdefault(int(link["product_id"]), []).append(offer)

    compare_products: list[dict[str, Any]] = []
    for prod in products:
        pid = int(prod["id"])
        offers = offers_by_product.get(pid, [])
        has_pack_size_variance = _detect_pack_size_variance(offers)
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

        unit_priced = [o for o in in_stock_offers if o.get("unit_price") is not None]
        best_unit_offer: dict[str, Any] | None = None
        if unit_priced:
            prod_unit = prod.get("unit_type")
            if prod_unit and any(o.get("unit_type") == prod_unit for o in unit_priced):
                comparable = [o for o in unit_priced if o.get("unit_type") == prod_unit]
            else:
                present_units = [str(o["unit_type"]) for o in unit_priced if o.get("unit_type")]
                if len(set(present_units)) <= 1:
                    comparable = unit_priced
                else:
                    counts: dict[str, int] = {}
                    for ut in present_units:
                        counts[ut] = counts.get(ut, 0) + 1
                    max_count = max(counts.values())
                    tied = [ut for ut, cnt in counts.items() if cnt == max_count]
                    best_ut = best_offer.get("unit_type") if best_offer else None
                    target_ut = best_ut if best_ut in tied else tied[0]
                    comparable = [o for o in unit_priced if o.get("unit_type") == target_ut]
            min_unit = min(float(o["unit_price"]) for o in comparable)
            for o in comparable:
                if float(o["unit_price"]) == min_unit:
                    o["is_best_unit_value"] = True
                    if best_unit_offer is None:
                        best_unit_offer = o

        window_mins = [
            float(o["min_30d_price"])
            for o in offers
            if o["min_30d_price"] is not None
        ]
        product_min_30d = min(window_mins) if window_mins else None
        best_price = best_offer["price"] if best_offer is not None else None
        best_unit_price = (
            best_offer["unit_price"]
            if (best_offer is not None and best_offer["unit_price"] is not None)
            else (best_unit_offer["unit_price"] if best_unit_offer is not None else None)
        )
        best_unit_type = (
            best_offer["unit_type"]
            if (best_offer is not None and best_offer["unit_type"] is not None)
            else (best_unit_offer["unit_type"] if best_unit_offer is not None else None)
        )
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
                "category": prod["category"],
                "created_at": prod["created_at"],
                "best_store_slug": best_offer["store_slug"] if best_offer is not None else None,
                "best_sku_link_id": best_offer["sku_link_id"] if best_offer is not None else None,
                "best_price": best_price,
                "best_unit_price": best_unit_price,
                "best_unit_type": best_unit_type,
                "has_pack_size_variance": has_pack_size_variance,
                "best_unit_value_store_slug": (
                    best_unit_offer["store_slug"] if best_unit_offer is not None else None
                ),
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
        SELECT sl.*, s.slug AS store_slug, s.name AS store_name, s.source_type AS source_type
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
                "source_type": link["source_type"],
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
        "category": prod["category"],
        "days": days,
        "dates": sorted(all_dates),
        "series": series,
    }


_GROCERY_SELECT_SQL = """
SELECT
    gl.*,
    p.name AS product_name,
    p.target_query AS product_target_query
FROM grocery_list gl
LEFT JOIN products p ON p.id = gl.product_id
"""


def _hydrate_grocery_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["checked"] = bool(item["checked"])
    return item


def list_grocery_list(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all categorized grocery list items ordered unchecked-first then by id."""
    rows = conn.execute(f"{_GROCERY_SELECT_SQL} ORDER BY gl.checked ASC, gl.id ASC").fetchall()
    return [_hydrate_grocery_row(row) for row in rows]


def get_grocery_list_item(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    """Return a single grocery list item joined with optional watchlist product metadata."""
    row = conn.execute(f"{_GROCERY_SELECT_SQL} WHERE gl.id = ?", (item_id,)).fetchone()
    return _hydrate_grocery_row(row) if row is not None else None


def create_grocery_list_item(
    conn: sqlite3.Connection,
    *,
    name: str,
    category: str | None = None,
    quantity: int = 1,
    product_id: int | None = None,
    checked: bool = False,
    notes: str | None = None,
) -> dict[str, Any]:
    """Insert a categorized grocery list item, inheriting category from linked product if omitted."""
    prod_row: sqlite3.Row | None = None
    if product_id is not None:
        prod_row = conn.execute(
            "SELECT id, category FROM products WHERE id = ?",
            (product_id,),
        ).fetchone()
        if prod_row is None:
            raise ValueError(f"Product {product_id} not found")

    effective_category = (
        category
        or (prod_row["category"] if prod_row is not None else None)
        or DEFAULT_GROCERY_CATEGORY
    )
    cursor = conn.execute(
        """
        INSERT INTO grocery_list (name, category, quantity, product_id, checked, notes)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            effective_category,
            quantity,
            product_id,
            1 if checked else 0,
            notes,
        ),
    )
    assert cursor.lastrowid is not None
    item = get_grocery_list_item(conn, int(cursor.lastrowid))
    assert item is not None
    return item


def update_grocery_list_item(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    fields_set: set[str],
    name: str | None = None,
    category: str | None = None,
    quantity: int | None = None,
    product_id: int | None = None,
    checked: bool | None = None,
    notes: str | None = None,
) -> dict[str, Any] | None:
    """Partially update an existing grocery list item and return the hydrated row."""
    existing = conn.execute(
        "SELECT id FROM grocery_list WHERE id = ?",
        (item_id,),
    ).fetchone()
    if existing is None:
        return None

    if "product_id" in fields_set and product_id is not None:
        prod_row = conn.execute(
            "SELECT id FROM products WHERE id = ?",
            (product_id,),
        ).fetchone()
        if prod_row is None:
            raise ValueError(f"Product {product_id} not found")

    updates: list[str] = []
    params: list[Any] = []
    for field, value in (
        ("name", name),
        ("category", category),
        ("quantity", quantity),
        ("product_id", product_id),
        ("checked", (1 if checked else 0) if checked is not None else None),
        ("notes", notes),
    ):
        if field in fields_set:
            updates.append(f"{field} = ?")
            params.append(value)

    if updates:
        updates.append("updated_at = datetime('now')")
        params.append(item_id)
        conn.execute(
            f"UPDATE grocery_list SET {', '.join(updates)} WHERE id = ?",
            params,
        )

    return get_grocery_list_item(conn, item_id)


def delete_grocery_list_item(conn: sqlite3.Connection, item_id: int) -> bool:
    """Delete a grocery list item by id, returning True if a row was removed."""
    cursor = conn.execute("DELETE FROM grocery_list WHERE id = ?", (item_id,))
    return cursor.rowcount > 0


def list_active_sku_links(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all linked SKUs joined with store metadata for scheduled scraping."""
    rows = conn.execute(
        """
        SELECT
            sl.*,
            s.slug AS store_slug,
            s.name AS store_name,
            s.base_url AS base_url,
            s.source_type AS source_type
        FROM sku_links sl
        JOIN stores s ON s.id = sl.store_id
        ORDER BY s.id ASC, sl.id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]
