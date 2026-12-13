"""Asyncio-locked watchlist scrape orchestrator and APScheduler lifecycle."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from backend.database import (
    get_db,
    get_user_settings,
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
    invoke_quote_pickup_batch,
    invoke_resolve_pickup_session,
)
from backend.scrapers.vtex import (
    _DEFAULT_HEADERS,
    _DEFAULT_TIMEOUT,
    HTTP_POOL_LIMITS,
    VtexAdapter,
    _StatelessCookieJar,
)

logger = logging.getLogger(__name__)

_SAO_PAULO_TZ = ZoneInfo("America/Sao_Paulo")
_DEFAULT_CEP = "31270110"

SCRAPE_LOCK = asyncio.Lock()
_scheduler: AsyncIOScheduler | None = None

AdapterFactory = Callable[[str, str], StoreAdapter]


def _default_adapter_factory(store_slug: str, base_url: str) -> StoreAdapter:
    return VtexAdapter(store_slug=store_slug, base_url=base_url)


_BASE_DEFAULT_ADAPTER_FACTORY = _default_adapter_factory


def _session_from_row(
    row: dict[str, Any],
    *,
    home_lat: float | None = None,
    home_lng: float | None = None,
) -> StoreSessionConfig:
    return StoreSessionConfig(
        store_slug=str(row["store_slug"]),
        base_url=str(row["base_url"]),
        cep=str(row["cep"]),
        pickup_point_id=row.get("pickup_point_id"),
        pickup_branch_name=row.get("pickup_branch_name"),
        branch_address=row.get("branch_address"),
        branch_neighborhood=row.get("branch_neighborhood"),
        latitude=row.get("latitude"),
        longitude=row.get("longitude"),
        home_lat=home_lat,
        home_lng=home_lng,
        maps_url=row.get("maps_url"),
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
    *,
    home_lat: float | None = None,
    home_lng: float | None = None,
) -> tuple[dict[str, StoreSessionConfig], set[str]]:
    """Resolve missing store sessions over HTTP without holding SQLite connections."""
    resolved: dict[str, StoreSessionConfig] = {}
    failed_slugs: set[str] = set()

    async def _resolve_one(store: dict[str, Any]) -> tuple[str, StoreSessionConfig | None]:
        slug = str(store["slug"])
        adapter = adapters[slug]
        try:
            session = await invoke_resolve_pickup_session(
                adapter,
                cep,
                home_lat=home_lat,
                home_lng=home_lng,
            )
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
            user_settings = get_user_settings(conn)
        home_lat = user_settings.get("home_lat")
        home_lng = user_settings.get("home_lng")

        stores_by_slug: dict[str, dict[str, Any]] = {str(s["slug"]): s for s in stores}
        sku_links = [
            link
            for link in sku_links
            if link.get("source_type") != "manual"
            and stores_by_slug.get(str(link["store_slug"]), {}).get("source_type") != "manual"
        ]
        if not sku_links:
            return {
                "status": "ok",
                "scraped": 0,
                "in_stock": 0,
                "errors": 0,
                "skipped_locked": False,
            }

        sessions_by_slug: dict[str, StoreSessionConfig] = {
            str(row["store_slug"]): _session_from_row(
                row, home_lat=home_lat, home_lng=home_lng
            )
            for row in session_rows
            if row.get("source_type") != "manual"
            and stores_by_slug.get(str(row["store_slug"]), {}).get("source_type") != "manual"
        }
        needed_slugs = {str(link["store_slug"]) for link in sku_links}

        use_shared_pool = (
            adapter_factory is None
            and _default_adapter_factory is _BASE_DEFAULT_ADAPTER_FACTORY
        )

        async with AsyncExitStack() as stack:
            if use_shared_pool:
                pool_client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        timeout=_DEFAULT_TIMEOUT,
                        headers=_DEFAULT_HEADERS,
                        follow_redirects=True,
                        limits=HTTP_POOL_LIMITS,
                        cookies=_StatelessCookieJar(),
                    )
                )
                adapters: dict[str, StoreAdapter] = {
                    slug: VtexAdapter(
                        store_slug=slug,
                        base_url=str(stores_by_slug[slug]["base_url"]),
                        client=pool_client,
                    )
                    for slug in needed_slugs
                    if slug in stores_by_slug
                }
            else:
                adapters = {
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
                    missing_stores,
                    adapters,
                    default_cep,
                    home_lat=home_lat,
                    home_lng=home_lng,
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
                                branch_address=sess.branch_address,
                                branch_neighborhood=sess.branch_neighborhood,
                                latitude=sess.latitude,
                                longitude=sess.longitude,
                                maps_url=sess.maps_url,
                                seller_id=sess.seller_id,
                                sales_channel=sess.sales_channel,
                                region_id=sess.region_id,
                                cookies=sess.cookies,
                                user_agent=sess.user_agent,
                            )
                    sessions_by_slug.update(newly_resolved)

            pre_quote_snapshots = {
                slug: (
                    sess.pickup_point_id,
                    sess.pickup_branch_name,
                    sess.branch_address,
                    sess.branch_neighborhood,
                    sess.latitude,
                    sess.longitude,
                    sess.maps_url,
                )
                for slug, sess in sessions_by_slug.items()
            }

            # 3. Group active SKU links by store and batch-quote stores concurrently (no DB locks open).
            links_by_slug: dict[str, list[dict[str, Any]]] = defaultdict(list)
            pre_errors = 0
            for link in sku_links:
                slug = str(link["store_slug"])
                if (
                    slug in failed_store_slugs
                    or slug not in sessions_by_slug
                    or slug not in adapters
                ):
                    pre_errors += 1
                    continue
                links_by_slug[slug].append(link)

            async def _quote_store_batch(
                slug: str, store_links: list[dict[str, Any]]
            ) -> list[tuple[int, PickupQuote | None]]:
                adapter = adapters[slug]
                session = sessions_by_slug[slug]
                candidates = [_candidate_from_link(link) for link in store_links]
                link_ids = [int(link["id"]) for link in store_links]

                async def _fallback_per_sku() -> list[tuple[int, PickupQuote | None]]:
                    sem = asyncio.Semaphore(5)

                    async def _one(link: dict[str, Any]) -> tuple[int, PickupQuote | None]:
                        async with sem:
                            return await _quote_single_link(link, adapter, session)

                    return list(await asyncio.gather(*(_one(lk) for lk in store_links)))

                if callable(getattr(adapter, "quote_pickup_batch", None)):
                    try:
                        quotes = await invoke_quote_pickup_batch(
                            adapter, candidates, session
                        )
                        if len(quotes) == len(link_ids):
                            return list(zip(link_ids, quotes))
                        logger.warning(
                            "Batch quote length mismatch for %s (%d != %d); falling back per-SKU",
                            slug,
                            len(quotes),
                            len(link_ids),
                        )
                    except (StoreAdapterError, Exception) as exc:  # noqa: BLE001
                        logger.warning(
                            "Batch quote error for %s (%d SKUs): %s",
                            slug,
                            len(store_links),
                            exc,
                        )
                    if len(store_links) == 1:
                        return [(link_ids[0], None)]
                    return await _fallback_per_sku()

                return await _fallback_per_sku()

            store_batches = (
                await asyncio.gather(
                    *(
                        _quote_store_batch(slug, store_links)
                        for slug, store_links in links_by_slug.items()
                    )
                )
                if links_by_slug
                else []
            )
            quote_results: list[tuple[int, PickupQuote | None]] = [
                item for batch in store_batches for item in batch
            ]

        mutated_sessions = [
            sess
            for slug, sess in sessions_by_slug.items()
            if sess.pickup_point_id
            and (
                sess.pickup_point_id,
                sess.pickup_branch_name,
                sess.branch_address,
                sess.branch_neighborhood,
                sess.latitude,
                sess.longitude,
                sess.maps_url,
            )
            != pre_quote_snapshots.get(slug)
        ]
        if mutated_sessions:
            with get_db() as conn:
                for sess in mutated_sessions:
                    upsert_store_session(
                        conn,
                        store_slug=sess.store_slug,
                        cep=sess.cep,
                        pickup_point_id=sess.pickup_point_id,
                        pickup_branch_name=sess.pickup_branch_name or sess.pickup_point_name,
                        branch_address=sess.branch_address,
                        branch_neighborhood=sess.branch_neighborhood,
                        latitude=sess.latitude,
                        longitude=sess.longitude,
                        maps_url=sess.maps_url,
                        seller_id=sess.seller_id,
                        sales_channel=sess.sales_channel,
                        region_id=sess.region_id,
                        cookies=sess.cookies,
                        user_agent=sess.user_agent,
                    )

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
