"""CLI entrypoint for manual watchlist scraping and Click & Collect seeding."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable
from typing import Any

from backend.database import (
    create_product,
    get_db,
    get_user_settings,
    init_db,
    link_sku,
    list_stores,
    list_watchlist,
    upsert_store_session,
)
from backend.scheduler import run_watchlist_scrape
from backend.scrapers.base import (
    CatalogCandidate,
    StoreAdapter,
    StoreSessionConfig,
    invoke_resolve_pickup_session,
)
from backend.scrapers.vtex import DEFAULT_VTEX_STORES, VtexAdapter

AdapterFactory = Callable[[str, str], StoreAdapter]


def _default_adapter_factory(store_slug: str, base_url: str) -> StoreAdapter:
    return VtexAdapter(store_slug=store_slug, base_url=base_url)


async def _seed_watchlist(
    *,
    query: str,
    cep: str,
    name: str | None = None,
    unit_type: str | None = None,
    store_slugs: list[str] | None = None,
    adapter_factory: AdapterFactory | None = None,
) -> dict[str, Any]:
    """Resolve store sessions, search stores for query, and persist product + SKU links."""
    init_db()
    factory = adapter_factory or _default_adapter_factory
    target_slugs = store_slugs or list(DEFAULT_VTEX_STORES.keys())

    with get_db() as conn:
        stores = list_stores(conn)
        user_settings = get_user_settings(conn)
    home_lat = user_settings.get("home_lat")
    home_lng = user_settings.get("home_lng")
    stores_by_slug = {str(store["slug"]): store for store in stores}

    selected_stores = [stores_by_slug[slug] for slug in target_slugs if slug in stores_by_slug]

    async def _resolve_and_search(
        store: dict[str, Any],
    ) -> tuple[str, StoreSessionConfig | None, CatalogCandidate | None]:
        slug = str(store["slug"])
        adapter = factory(slug, str(store["base_url"]))
        session = await invoke_resolve_pickup_session(
            adapter,
            cep,
            home_lat=home_lat,
            home_lng=home_lng,
        )
        candidates = await adapter.search_catalog(query, session, limit=1)
        return slug, session, (candidates[0] if candidates else None)

    results = await asyncio.gather(*(_resolve_and_search(store) for store in selected_stores))

    linked_stores: list[str] = []
    with get_db() as conn:
        existing_products = [
            p for p in list_watchlist(conn) if str(p["target_query"]).lower() == query.lower()
        ]
        if existing_products:
            product = existing_products[0]
        else:
            product = create_product(
                conn,
                name=(name or query).strip(),
                target_query=query.strip(),
                unit_type=unit_type,
            )

        product_id = int(product["id"])
        for slug, session, candidate in results:
            if session is not None:
                upsert_store_session(
                    conn,
                    store_slug=slug,
                    cep=session.cep,
                    pickup_point_id=session.pickup_point_id,
                    pickup_branch_name=session.pickup_branch_name,
                    branch_address=session.branch_address,
                    branch_neighborhood=session.branch_neighborhood,
                    latitude=session.latitude,
                    longitude=session.longitude,
                    maps_url=session.maps_url,
                    seller_id=session.seller_id,
                    sales_channel=session.sales_channel,
                    region_id=session.region_id,
                    cookies=session.cookies,
                    user_agent=session.user_agent,
                )
            if candidate is not None:
                link_sku(
                    conn,
                    product_id=product_id,
                    store_slug=slug,
                    sku_id=candidate.sku_id,
                    title=candidate.title,
                    seller_id=candidate.seller_id,
                    public_url=candidate.public_url,
                    measurement_unit=candidate.measurement_unit,
                    unit_multiplier=candidate.unit_multiplier,
                )
                linked_stores.append(slug)

    return {
        "status": "ok",
        "product_id": product_id,
        "query": query,
        "linked_stores": linked_stores,
    }


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for BH Grocery Scout."""
    parser = argparse.ArgumentParser(
        prog="python -m backend.cli",
        description="BH Grocery Scout CLI for Click & Collect watchlist scraping and seeding.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scrape_parser = subparsers.add_parser("scrape", help="Run a watchlist Click & Collect scrape.")
    scrape_parser.add_argument(
        "--skip-if-locked",
        action="store_true",
        help="Skip execution if another scrape is already running.",
    )

    seed_parser = subparsers.add_parser(
        "seed",
        help="Resolve BH Click & Collect sessions and seed a watchlist product from store search.",
    )
    seed_parser.add_argument("query", help="Product search query (e.g., 'arroz 5kg').")
    seed_parser.add_argument("--cep", default="31270110", help="BH CEP (default: 31270110).")
    seed_parser.add_argument("--name", default=None, help="Display product name (defaults to query).")
    seed_parser.add_argument("--unit-type", default=None, choices=["kg", "L", "un"])
    default_stores = ",".join(DEFAULT_VTEX_STORES.keys())
    seed_parser.add_argument(
        "--stores",
        default=default_stores,
        help=f"Comma-separated store slugs (default: {default_stores}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute CLI subcommands and return process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "scrape":
        init_db()
        summary = asyncio.run(run_watchlist_scrape(skip_if_locked=bool(args.skip_if_locked)))
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if args.command == "seed":
        store_slugs = [s.strip() for s in str(args.stores).split(",") if s.strip()]
        summary = asyncio.run(
            _seed_watchlist(
                query=args.query,
                cep=args.cep,
                name=args.name,
                unit_type=args.unit_type,
                store_slugs=store_slugs,
                adapter_factory=_default_adapter_factory,
            )
        )
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
