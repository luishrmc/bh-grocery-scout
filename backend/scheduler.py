"""Asyncio-locked watchlist scrape orchestrator and APScheduler lifecycle."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from backend.database import (
    get_db,
    list_active_sku_links,
    list_store_sessions,
    list_stores,
    upsert_price_history,
    upsert_store_session,
)
from backend.scrapers.base import (
    CatalogCandidate,
    PickupQuote,
    StoreAdapter,
    StoreAdapterError,
    StoreSessionConfig,
)
from backend.scrapers.vtex import VtexAdapter

logger = logging.getLogger(__name__)

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")
_DEFAULT_CEP = "31270110"

SCRAPE_LOCK = asyncio.Lock()
_scheduler: AsyncIOScheduler | None = None

AdapterFactory = Callable[[str, str], StoreAdapter]


def _default_adapter_factory(store_slug: str, base_url: str) -> StoreAdapter:
    return VtexAdapter(store_slug=store_slug, base_url=base_url)


def _session_from_row(row: dict[str, Any]) -> StoreSessionConfig:
    return StoreSessionConfig(
        store_slug=str(row["store_slug"]),
        base_url=str(row["base_url"]),
        cep=str(row["cep"]),
        pickup_point_id=row.get("pickup_point_id"),
        pickup_branch_name=row.get("pickup_branch_name"),
        seller_id=str(row.get("seller_id") or "1"),
        sales_channel=str(row.get("sales_channel") or "1"),
        region_id=row.get("region_id"),
        user_agent=row.get("user_agent"),
        cookies=dict(row.get("cookies") or {}),
    )


def _candidate_from_link(link: dict[str, Any]) -> CatalogCandidate:
    return CatalogCandidate(
        sku_id=str(link["sku_id"]),
        product_id=str(link["product_id"]),
        title=str(link["title"]),
        seller_id=str(link.get("seller_id") or "1"),
        measurement_unit=link.get("measurement_unit"),
        unit_multiplier=float(link.get("unit_multiplier") or 1.0),
        public_url=link.get("public_url"),
    )


async def _resolve_missing_sessions(
    missing_stores: list[dict[str, Any]],
    adapters: dict[str, StoreAdapter],
    cep: str,
) -> tuple[dict[str, StoreSessionConfig], set[str]]:
    """Resolve missing store sessions over HTTP without holding SQLite connections."""
    resolved: dict[str, StoreSessionConfig] = {}
    failed_slugs: set[str] = set()

    async def _resolve_one(store: dict[str, Any]) -> tuple[str, StoreSessionConfig | None]:
        slug = str(store["slug"])
        adapter = adapters[slug]
        try:
            session = await adapter.resolve_pickup_session(cep)
            return slug, session
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to resolve pickup session for %s: %s", slug, exc)
            return slug, None

    results = await asyncio.gather(*(_resolve_one(store) for store in missing_stores))
    for slug, session in results:
        if session is None:
            failed_slugs.add(slug)
        else:
            resolved[slug] = session
    return resolved, failed_slugs


async def _quote_single_link(
    link: dict[str, Any],
    adapter: StoreAdapter,
    session: StoreSessionConfig,
) -> tuple[int, PickupQuote | None]:
    """Quote a single SKU link over HTTP without holding SQLite connections."""
    link_id = int(link["id"])
    candidate = _candidate_from_link(link)
    try:
        quote = await adapter.quote_pickup(candidate, session)
        return link_id, quote
    except StoreAdapterError as exc:
        logger.warning("Adapter error quoting %s (%s): %s", link["store_slug"], link["sku_id"], exc)
        return link_id, None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Unexpected error quoting %s (%s): %s", link["store_slug"], link["sku_id"], exc)
        return link_id, None


async def run_watchlist_scrape(
    adapter_factory: AdapterFactory | None = None,
    skip_if_locked: bool = False,
) -> dict[str, Any]:
    """Run a full watchlist Click & Collect scrape guarded by SCRAPE_LOCK."""
    if skip_if_locked and SCRAPE_LOCK.locked():
        return {
            "status": "skipped",
            "scraped": 0,
            "in_stock": 0,
            "errors": 0,
            "skipped_locked": True,
        }

    factory = adapter_factory or _default_adapter_factory

    async with SCRAPE_LOCK:
        # 1. Read active SKU links and cached sessions, then close DB before any HTTP await.
        with get_db() as conn:
            sku_links = list_active_sku_links(conn)
            session_rows = list_store_sessions(conn)
            stores = list_stores(conn)

        if not sku_links:
            return {
                "status": "ok",
                "scraped": 0,
                "in_stock": 0,
                "errors": 0,
                "skipped_locked": False,
            }

        sessions_by_slug: dict[str, StoreSessionConfig] = {
            str(row["store_slug"]): _session_from_row(row) for row in session_rows
        }
        stores_by_slug: dict[str, dict[str, Any]] = {str(s["slug"]): s for s in stores}
        needed_slugs = {str(link["store_slug"]) for link in sku_links}

        adapters: dict[str, StoreAdapter] = {
            slug: factory(slug, str(stores_by_slug[slug]["base_url"]))
            for slug in needed_slugs
            if slug in stores_by_slug
        }

        # 2. Resolve any missing store sessions over HTTP, then persist in a short write tx.
        missing_stores = [
            stores_by_slug[slug]
            for slug in sorted(needed_slugs)
            if slug in adapters and slug not in sessions_by_slug
        ]
        failed_store_slugs: set[str] = set()
        if missing_stores:
            default_cep = os.environ.get("SCOUT_DEFAULT_CEP", _DEFAULT_CEP)
            newly_resolved, failed_store_slugs = await _resolve_missing_sessions(
                missing_stores, adapters, default_cep
            )
            if newly_resolved:
                with get_db() as conn:
                    for slug, sess in newly_resolved.items():
                        upsert_store_session(
                            conn,
                            store_slug=slug,
                            cep=sess.cep,
                            pickup_point_id=sess.pickup_point_id,
                            pickup_branch_name=sess.pickup_branch_name,
                            seller_id=sess.seller_id,
                            sales_channel=sess.sales_channel,
                            region_id=sess.region_id,
                            cookies=sess.cookies,
                            user_agent=sess.user_agent,
                        )
                sessions_by_slug.update(newly_resolved)

        # 3. Quote all eligible SKU links concurrently over HTTP (no DB connections open).
        quote_tasks = []
        pre_errors = 0
        for link in sku_links:
            slug = str(link["store_slug"])
            if slug in failed_store_slugs or slug not in sessions_by_slug or slug not in adapters:
                pre_errors += 1
                continue
            quote_tasks.append(_quote_single_link(link, adapters[slug], sessions_by_slug[slug]))

        quote_results = await asyncio.gather(*quote_tasks) if quote_tasks else []

        # 4. Commit each resulting quote atomically in short SQLite write transactions.
        scraped = 0
        in_stock = 0
        errors = pre_errors

        for link_id, quote in quote_results:
            if quote is None:
                errors += 1
                continue
            with get_db() as conn:
                upsert_price_history(
                    conn,
                    sku_link_id=link_id,
                    scraped_date=quote.scraped_date,
                    in_stock=quote.in_stock,
                    shipping_estimate=quote.shipping_estimate,
                    in_store_now=quote.in_store_now,
                    price=quote.price,
                    list_price=quote.list_price,
                    unit_price=quote.unit_price,
                    unit_type=quote.unit_type,
                    wholesale_price=quote.wholesale_price,
                    wholesale_min_qty=quote.wholesale_min_qty,
                )
            scraped += 1
            if quote.in_stock:
                in_stock += 1

        return {
            "status": "ok",
            "scraped": scraped,
            "in_stock": in_stock,
            "errors": errors,
            "skipped_locked": False,
        }


def start_scheduler() -> AsyncIOScheduler:
    """Start the 2x/day America/Sao_Paulo APScheduler job if not already running."""
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return _scheduler

    scheduler = AsyncIOScheduler(timezone=_SAO_PAULO_TZ)
    scheduler.add_job(
        run_watchlist_scrape,
        trigger=CronTrigger(hour="8,18", minute=0, timezone=_SAO_PAULO_TZ),
        kwargs={"skip_if_locked": True},
        id="watchlist_scrape",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.start()
    _scheduler = scheduler
    return scheduler


def stop_scheduler() -> None:
    """Shut down the running APScheduler instance cleanly."""
    global _scheduler
    if _scheduler is not None:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)
        _scheduler = None
