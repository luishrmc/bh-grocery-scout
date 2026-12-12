"""Offline tests for scrape scheduler, asyncio.Lock concurrency, API trigger, and CLI."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from backend.database import (
    create_product,
    get_db,
    init_db,
    link_sku,
    list_watchlist,
    local_today,
    upsert_store_session,
)
from backend.scrapers.base import (
    CatalogCandidate,
    PickupQuote,
    StoreAdapterError,
    StoreSessionConfig,
)


class FakeStoreAdapter:
    """Fake StoreAdapter at the public seam for offline scheduler and CLI tests."""

    def __init__(
        self,
        store_slug: str,
        base_url: str,
        *,
        db_path: Path,
        prices: dict[str, float] | None = None,
        fail_skus: set[str] | None = None,
        delay: float = 0.0,
        active_tracker: dict[str, int] | None = None,
    ) -> None:
        self.store_slug = store_slug
        self.base_url = base_url
        self.db_path = db_path
        self.prices = prices or {}
        self.fail_skus = fail_skus or set()
        self.delay = delay
        self.active_tracker = active_tracker
        self.resolved_ceps: list[str] = []

    async def resolve_pickup_session(
        self, cep: str, pickup_point_id: str | None = None
    ) -> StoreSessionConfig:
        self.resolved_ceps.append(cep)
        self._assert_no_sqlite_write_lock()
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        return StoreSessionConfig(
            store_slug=self.store_slug,
            base_url=self.base_url,
            cep=cep,
            pickup_point_id=pickup_point_id or f"{self.store_slug}_pickup_1",
            pickup_branch_name=f"{self.store_slug.title()} Pampulha",
            seller_id="1",
            sales_channel="2" if self.store_slug == "carrefour" else "1",
        )

    async def search_catalog(
        self, query: str, session: StoreSessionConfig, limit: int = 10
    ) -> list[CatalogCandidate]:
        self._assert_no_sqlite_write_lock()
        return [
            CatalogCandidate(
                sku_id=f"{self.store_slug}-100",
                product_id=f"{self.store_slug}-p1",
                title=f"{query} {self.store_slug}",
                seller_id=session.seller_id,
                measurement_unit="kg",
                unit_multiplier=5.0,
                public_url=f"{self.base_url}/{self.store_slug}-100/p",
            )
        ][:limit]

    async def quote_pickup(
        self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
    ) -> PickupQuote:
        if self.active_tracker is not None:
            self.active_tracker["current"] += 1
            self.active_tracker["max"] = max(
                self.active_tracker["max"], self.active_tracker["current"]
            )
        try:
            self._assert_no_sqlite_write_lock()
            if self.delay > 0:
                await asyncio.sleep(self.delay)
            if candidate.sku_id in self.fail_skus:
                raise StoreAdapterError(f"Simulated error for {candidate.sku_id}")
            price = self.prices.get(candidate.sku_id, 29.90)
            return PickupQuote(
                store_slug=self.store_slug,
                sku_id=candidate.sku_id,
                seller_id=candidate.seller_id,
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name,
                in_stock=True,
                price=price,
                list_price=price + 2.0,
                unit_price=round(price / 5.0, 2),
                unit_type="kg",
                public_url=candidate.public_url,
                scraped_date=local_today(),
            )
        finally:
            if self.active_tracker is not None:
                self.active_tracker["current"] -= 1

    def _assert_no_sqlite_write_lock(self) -> None:
        """Verify no SQLite write transaction is held open across await network calls."""
        conn = sqlite3.connect(str(self.db_path), timeout=0.05)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("ROLLBACK;")
        finally:
            conn.close()


def test_run_watchlist_scrape_commits_quotes_without_holding_db_lock(
    isolated_db_path: Path,
) -> None:
    """run_watchlist_scrape resolves missing sessions, quotes SKUs, and commits atomically."""
    from backend.scheduler import run_watchlist_scrape

    init_db(isolated_db_path)
    with get_db(isolated_db_path) as conn:
        upsert_store_session(
            conn,
            store_slug="carrefour",
            cep="31270110",
            pickup_point_id="1_100",
            pickup_branch_name="HIPERMERCADO PAMPULHA",
            sales_channel="2",
        )
        # Intentionally leave supernosso without a saved session to test auto-resolution.
        product = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        link_sku(
            conn,
            product_id=int(product["id"]),
            store_slug="carrefour",
            sku_id="crf-5kg",
            title="Arroz 5kg Carrefour",
            unit_multiplier=5.0,
        )
        link_sku(
            conn,
            product_id=int(product["id"]),
            store_slug="supernosso",
            sku_id="sn-5kg",
            title="Arroz 5kg Supernosso",
            unit_multiplier=5.0,
        )

    def adapter_factory(slug: str, base_url: str) -> FakeStoreAdapter:
        return FakeStoreAdapter(
            slug,
            base_url,
            db_path=isolated_db_path,
            prices={"crf-5kg": 27.90, "sn-5kg": 25.50},
        )

    summary = asyncio.run(run_watchlist_scrape(adapter_factory=adapter_factory))
    assert summary["status"] == "ok"
    assert summary["scraped"] == 2
    assert summary["in_stock"] == 2
    assert summary["errors"] == 0
    assert summary["skipped_locked"] is False

    with get_db(isolated_db_path) as conn:
        watchlist = list_watchlist(conn)
    assert len(watchlist) == 1
    prices_by_sku = {
        link["sku_id"]: link["latest_price"]["price"] for link in watchlist[0]["sku_links"]
    }
    assert prices_by_sku == {"crf-5kg": 27.90, "sn-5kg": 25.50}


def test_scrape_lock_serializes_and_skips_when_requested(isolated_db_path: Path) -> None:
    """SCRAPE_LOCK serializes concurrent runs and skip_if_locked=True returns immediately."""
    from backend.scheduler import run_watchlist_scrape

    init_db(isolated_db_path)
    with get_db(isolated_db_path) as conn:
        upsert_store_session(
            conn,
            store_slug="carrefour",
            cep="31270110",
            pickup_point_id="1_100",
            sales_channel="2",
        )
        product = create_product(conn, name="Feijao 1kg", target_query="feijao 1kg", unit_type="kg")
        link_sku(
            conn,
            product_id=int(product["id"]),
            store_slug="carrefour",
            sku_id="crf-feijao",
            title="Feijao 1kg Carrefour",
            unit_multiplier=1.0,
        )

    tracker = {"current": 0, "max": 0}

    def slow_factory(slug: str, base_url: str) -> FakeStoreAdapter:
        return FakeStoreAdapter(
            slug,
            base_url,
            db_path=isolated_db_path,
            delay=0.08,
            active_tracker=tracker,
        )

    async def _exercise() -> tuple[dict, dict, dict]:
        first_task = asyncio.create_task(run_watchlist_scrape(adapter_factory=slow_factory))
        await asyncio.sleep(0.02)
        skipped = await run_watchlist_scrape(adapter_factory=slow_factory, skip_if_locked=True)
        second = await run_watchlist_scrape(adapter_factory=slow_factory, skip_if_locked=False)
        first = await first_task
        return first, skipped, second

    first_res, skipped_res, second_res = asyncio.run(_exercise())
    assert tracker["max"] == 1
    assert first_res["status"] == "ok"
    assert first_res["scraped"] == 1
    assert skipped_res == {
        "status": "skipped",
        "scraped": 0,
        "in_stock": 0,
        "errors": 0,
        "skipped_locked": True,
    }
    assert second_res["status"] == "ok"
    assert second_res["scraped"] == 1


def test_partial_scrape_error_commits_healthy_skus(isolated_db_path: Path) -> None:
    """A single SKU failure increments errors without aborting healthy SKU commits."""
    from backend.scheduler import run_watchlist_scrape

    init_db(isolated_db_path)
    with get_db(isolated_db_path) as conn:
        upsert_store_session(
            conn, store_slug="carrefour", cep="31270110", pickup_point_id="1_100", sales_channel="2"
        )
        upsert_store_session(
            conn, store_slug="supernosso", cep="31270110", pickup_point_id="56", sales_channel="1"
        )
        product = create_product(conn, name="Cafe 500g", target_query="cafe 500g", unit_type="kg")
        link_sku(
            conn,
            product_id=int(product["id"]),
            store_slug="carrefour",
            sku_id="crf-bad",
            title="Cafe 500g Carrefour",
        )
        link_sku(
            conn,
            product_id=int(product["id"]),
            store_slug="supernosso",
            sku_id="sn-good",
            title="Cafe 500g Supernosso",
        )

    def factory(slug: str, base_url: str) -> FakeStoreAdapter:
        return FakeStoreAdapter(
            slug,
            base_url,
            db_path=isolated_db_path,
            prices={"sn-good": 18.40},
            fail_skus={"crf-bad"},
        )

    summary = asyncio.run(run_watchlist_scrape(adapter_factory=factory))
    assert summary["scraped"] == 1
    assert summary["in_stock"] == 1
    assert summary["errors"] == 1


def test_post_scrape_run_endpoint_and_scheduler_lifespan(
    isolated_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/scrape/run executes watchlist scrape and lifespan manages APScheduler."""
    from fastapi.testclient import TestClient

    from backend import scheduler as sched_mod
    from backend.main import app

    def factory(slug: str, base_url: str) -> FakeStoreAdapter:
        return FakeStoreAdapter(
            slug,
            base_url,
            db_path=isolated_db_path,
            prices={"crf-api": 22.10},
        )

    monkeypatch.setattr(sched_mod, "_default_adapter_factory", factory)

    with TestClient(app) as client:
        assert sched_mod._scheduler is not None
        assert sched_mod._scheduler.running is True

        resp_create = client.post(
            "/api/watchlist",
            json={
                "name": "Azeite 500ml",
                "target_query": "azeite 500ml",
                "unit_type": "L",
                "sku_links": [
                    {
                        "store_slug": "carrefour",
                        "sku_id": "crf-api",
                        "title": "Azeite 500ml Carrefour",
                    }
                ],
            },
        )
        assert resp_create.status_code == 201

        resp_scrape = client.post("/api/scrape/run")
        assert resp_scrape.status_code == 200
        assert resp_scrape.json() == {
            "status": "ok",
            "scraped": 1,
            "in_stock": 1,
            "errors": 0,
            "skipped_locked": False,
        }

    assert sched_mod._scheduler is None


def test_cli_help_exits_zero_without_network() -> None:
    """python -m backend.cli --help exits 0 without network calls."""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "backend.cli", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "scrape" in proc.stdout
    assert "seed" in proc.stdout


def test_cli_scrape_and_seed_commands(
    isolated_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """backend.cli seed creates product + sku_links and scrape records pickup prices."""
    from backend import cli as cli_mod
    from backend import scheduler as sched_mod

    def factory(slug: str, base_url: str) -> FakeStoreAdapter:
        return FakeStoreAdapter(
            slug,
            base_url,
            db_path=isolated_db_path,
            prices={
                "carrefour-100": 26.90,
                "supernosso-100": 24.50,
                "atacadao-100": 23.90,
                "apoio-100": 24.20,
            },
        )

    monkeypatch.setattr(sched_mod, "_default_adapter_factory", factory)
    monkeypatch.setattr(cli_mod, "_default_adapter_factory", factory)

    seed_rc = cli_mod.main(["seed", "arroz 5kg", "--cep", "31270110"])
    assert seed_rc == 0

    scrape_rc = cli_mod.main(["scrape"])
    assert scrape_rc == 0

    with get_db(isolated_db_path) as conn:
        watchlist = list_watchlist(conn)
    assert len(watchlist) == 1
    assert watchlist[0]["target_query"] == "arroz 5kg"
    prices = {link["store_slug"]: link["latest_price"]["price"] for link in watchlist[0]["sku_links"]}
    assert prices == {
        "carrefour": 26.90,
        "supernosso": 24.50,
        "atacadao": 23.90,
        "apoio": 24.20,
    }


def test_run_watchlist_scrape_persists_wholesale_tiers(isolated_db_path: Path) -> None:
    """run_watchlist_scrape commits wholesale_price and wholesale_min_qty for atacadao/apoio."""
    from backend.scheduler import run_watchlist_scrape

    init_db()
    with get_db(isolated_db_path) as conn:
        prod = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        link_sku(conn, product_id=prod["id"], store_slug="atacadao", sku_id="at-100", title="Arroz 5kg")
        link_sku(conn, product_id=prod["id"], store_slug="apoio", sku_id="ap-100", title="Arroz 5kg")

    class WholesaleFakeAdapter:
        def __init__(self, slug: str, base_url: str) -> None:
            self.slug = slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"{self.slug}-pp",
                sales_channel="5" if self.slug == "apoio" else "1",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return []

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            ws_price, ws_min = (23.90, 6) if self.slug == "atacadao" else (22.90, 3)
            return PickupQuote(
                store_slug=self.slug,
                sku_id=candidate.sku_id,
                seller_id="1",
                pickup_point_id=session.pickup_point_id,
                in_stock=True,
                shipping_estimate="2h",
                in_store_now=True,
                price=24.90,
                unit_price=4.98,
                unit_type="kg",
                wholesale_price=ws_price,
                wholesale_min_qty=ws_min,
                scraped_date="2026-12-12",
            )

    summary = asyncio.run(
        run_watchlist_scrape(
            adapter_factory=lambda slug, url: WholesaleFakeAdapter(slug, url)
        )
    )
    assert summary["status"] == "ok"
    assert summary["scraped"] == 2
    assert summary["in_stock"] == 2

    with get_db(isolated_db_path) as conn:
        watchlist = list_watchlist(conn)
    by_slug = {link["store_slug"]: link["latest_price"] for link in watchlist[0]["sku_links"]}
    assert by_slug["atacadao"]["wholesale_price"] == 23.90
    assert by_slug["atacadao"]["wholesale_min_qty"] == 6
    assert by_slug["apoio"]["wholesale_price"] == 22.90
    assert by_slug["apoio"]["wholesale_min_qty"] == 3


def test_run_watchlist_scrape_and_cli_seed_persist_branch_location(
    isolated_db_path: Path,
) -> None:
    """run_watchlist_scrape and cli._seed_watchlist persist all 5 branch location fields."""
    from backend.cli import _seed_watchlist
    from backend.database import list_store_sessions
    from backend.scheduler import run_watchlist_scrape

    class LocationFakeAdapter:
        def __init__(self, slug: str, base_url: str) -> None:
            self.slug = slug
            self.base_url = base_url

        async def resolve_pickup_session(
            self, cep: str, pickup_point_id: str | None = None
        ) -> StoreSessionConfig:
            return StoreSessionConfig(
                store_slug=self.slug,
                base_url=self.base_url,
                cep=cep,
                pickup_point_id=f"{self.slug}-pp",
                pickup_branch_name=f"{self.slug.title()} Pampulha",
                branch_address="Av. Carlos Luz, 4000",
                branch_neighborhood="Pampulha",
                latitude=-19.8654,
                longitude=-43.9632,
                maps_url="https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632",
            )

        async def search_catalog(
            self, query: str, session: StoreSessionConfig, limit: int = 10
        ) -> list[CatalogCandidate]:
            return [
                CatalogCandidate(
                    sku_id=f"{self.slug}-sku",
                    product_id=f"{self.slug}-prod",
                    title="Arroz 5kg",
                )
            ]

        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            return PickupQuote(
                store_slug=self.slug,
                sku_id=candidate.sku_id,
                seller_id="1",
                pickup_point_id=session.pickup_point_id,
                pickup_branch_name=session.pickup_branch_name,
                in_stock=True,
                price=20.0,
                unit_price=4.0,
                unit_type="kg",
                scraped_date="2026-12-12",
            )

    asyncio.run(
        _seed_watchlist(
            query="arroz 5kg",
            cep="31270110",
            store_slugs=["carrefour"],
            adapter_factory=lambda slug, url: LocationFakeAdapter(slug, url),
        )
    )
    with get_db(isolated_db_path) as conn:
        sessions = {s["store_slug"]: s for s in list_store_sessions(conn)}
    assert sessions["carrefour"]["branch_address"] == "Av. Carlos Luz, 4000"
    assert sessions["carrefour"]["branch_neighborhood"] == "Pampulha"
    assert sessions["carrefour"]["latitude"] == -19.8654
    assert sessions["carrefour"]["longitude"] == -43.9632
    assert (
        sessions["carrefour"]["maps_url"]
        == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
    )

    # Also verify run_watchlist_scrape persists location for newly resolved sessions
    with get_db(isolated_db_path) as conn:
        prod = create_product(conn, name="Feijao 1kg", target_query="feijao 1kg", unit_type="kg")
        link_sku(
            conn,
            product_id=int(prod["id"]),
            store_slug="supernosso",
            sku_id="sn-feijao",
            title="Feijao 1kg",
        )

    asyncio.run(
        run_watchlist_scrape(
            adapter_factory=lambda slug, url: LocationFakeAdapter(slug, url)
        )
    )
    with get_db(isolated_db_path) as conn:
        sessions = {s["store_slug"]: s for s in list_store_sessions(conn)}
    assert sessions["supernosso"]["branch_neighborhood"] == "Pampulha"
    assert (
        sessions["supernosso"]["maps_url"]
        == "https://www.google.com/maps/search/?api=1&query=-19.8654,-43.9632"
    )


def test_run_watchlist_scrape_batches_per_store_concurrently_without_db_lock(
    isolated_db_path: Path,
) -> None:
    from backend.scheduler import run_watchlist_scrape

    init_db(isolated_db_path)
    with get_db(isolated_db_path) as conn:
        upsert_store_session(
            conn, store_slug="carrefour", cep="31270110", pickup_point_id="1_100", sales_channel="2"
        )
        upsert_store_session(
            conn, store_slug="supernosso", cep="31270110", pickup_point_id="sn-1", sales_channel="1"
        )
        p1 = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        p2 = create_product(conn, name="Feijao 1kg", target_query="feijao 1kg", unit_type="kg")
        p3 = create_product(conn, name="Cafe 500g", target_query="cafe 500g", unit_type="kg")
        link_sku(conn, product_id=int(p1["id"]), store_slug="carrefour", sku_id="crf-1", title="Arroz 5kg")
        link_sku(conn, product_id=int(p2["id"]), store_slug="carrefour", sku_id="crf-2", title="Feijao 1kg")
        link_sku(conn, product_id=int(p3["id"]), store_slug="carrefour", sku_id="crf-3", title="Cafe 500g")
        link_sku(conn, product_id=int(p1["id"]), store_slug="supernosso", sku_id="sn-1", title="Arroz 5kg")
        link_sku(conn, product_id=int(p2["id"]), store_slug="supernosso", sku_id="sn-2", title="Feijao 1kg")

    batch_calls: dict[str, list[str]] = {}
    single_calls: list[str] = []
    concurrency = {"current": 0, "max": 0}

    class BatchFakeAdapter(FakeStoreAdapter):
        async def quote_pickup(
            self, candidate: CatalogCandidate, session: StoreSessionConfig, quantity: int = 1
        ) -> PickupQuote:
            single_calls.append(candidate.sku_id)
            return await super().quote_pickup(candidate, session, quantity=quantity)

        async def quote_pickup_batch(
            self,
            candidates: list[CatalogCandidate],
            session: StoreSessionConfig,
            quantity: int = 1,
        ) -> list[PickupQuote]:
            concurrency["current"] += 1
            concurrency["max"] = max(concurrency["max"], concurrency["current"])
            try:
                self._assert_no_sqlite_write_lock()
                await asyncio.sleep(0.03)
                batch_calls[self.store_slug] = [c.sku_id for c in candidates]
                return [
                    PickupQuote(
                        store_slug=self.store_slug,
                        sku_id=c.sku_id,
                        seller_id=c.seller_id,
                        pickup_point_id=session.pickup_point_id,
                        in_stock=True,
                        shipping_estimate="0bd",
                        in_store_now=True,
                        price=21.0,
                        unit_price=4.2,
                        unit_type="kg",
                        scraped_date=local_today(),
                    )
                    for c in candidates
                ]
            finally:
                concurrency["current"] -= 1

    summary = asyncio.run(
        run_watchlist_scrape(
            adapter_factory=lambda slug, url: BatchFakeAdapter(
                slug, url, db_path=isolated_db_path
            )
        )
    )
    assert summary == {
        "status": "ok",
        "scraped": 5,
        "in_stock": 5,
        "errors": 0,
        "skipped_locked": False,
    }
    assert batch_calls == {
        "carrefour": ["crf-1", "crf-2", "crf-3"],
        "supernosso": ["sn-1", "sn-2"],
    }
    assert single_calls == []
    assert concurrency["max"] == 2


def test_run_watchlist_scrape_batch_error_falls_back_per_sku(
    isolated_db_path: Path,
) -> None:
    from backend.scheduler import run_watchlist_scrape

    init_db(isolated_db_path)
    with get_db(isolated_db_path) as conn:
        upsert_store_session(
            conn, store_slug="carrefour", cep="31270110", pickup_point_id="1_100", sales_channel="2"
        )
        p1 = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        p2 = create_product(conn, name="Feijao 1kg", target_query="feijao 1kg", unit_type="kg")
        link_sku(conn, product_id=int(p1["id"]), store_slug="carrefour", sku_id="crf-ok", title="Arroz 5kg")
        link_sku(conn, product_id=int(p2["id"]), store_slug="carrefour", sku_id="crf-bad", title="Feijao 1kg")

    class FailingBatchAdapter(FakeStoreAdapter):
        async def quote_pickup_batch(
            self,
            candidates: list[CatalogCandidate],
            session: StoreSessionConfig,
            quantity: int = 1,
        ) -> list[PickupQuote]:
            raise StoreAdapterError("batch 500")

    summary = asyncio.run(
        run_watchlist_scrape(
            adapter_factory=lambda slug, url: FailingBatchAdapter(
                slug, url, db_path=isolated_db_path, fail_skus={"crf-bad"}
            )
        )
    )
    assert summary["status"] == "ok"
    assert summary["scraped"] == 1
    assert summary["in_stock"] == 1
    assert summary["errors"] == 1


def test_run_watchlist_scrape_skips_manual_stores_cleanly(
    isolated_db_path: Path,
) -> None:
    """S1C-6: run_watchlist_scrape skips 'manual' stores without adapter calls or errors."""
    from backend.database import create_manual_store, delete_product, log_manual_price
    from backend.scheduler import run_watchlist_scrape

    init_db(isolated_db_path)
    with get_db(isolated_db_path) as conn:
        upsert_store_session(
            conn,
            store_slug="carrefour",
            cep="31270110",
            pickup_point_id="1_100",
            sales_channel="2",
        )
        create_manual_store(
            conn,
            name="Sacolão Pampulha",
            slug="sacolao-pampulha",
            cep="31270110",
            latitude=-19.864,
            longitude=-43.970,
        )
        vtex_prod = create_product(conn, name="Arroz 5kg", target_query="arroz 5kg", unit_type="kg")
        link_sku(
            conn,
            product_id=int(vtex_prod["id"]),
            store_slug="carrefour",
            sku_id="crf-arroz",
            title="Arroz 5kg",
        )
        manual_prod = log_manual_price(
            conn,
            store_slug="sacolao-pampulha",
            product_name="Tomate Italiano 1kg",
            price=8.49,
            unit_type="kg",
        )

    adapter_calls: list[str] = []

    def tracking_factory(slug: str, base_url: str) -> FakeStoreAdapter:
        adapter_calls.append(slug)
        return FakeStoreAdapter(
            slug,
            base_url,
            db_path=isolated_db_path,
            prices={"crf-arroz": 23.90},
        )

    summary = asyncio.run(run_watchlist_scrape(adapter_factory=tracking_factory))
    assert summary == {
        "status": "ok",
        "scraped": 1,
        "in_stock": 1,
        "errors": 0,
        "skipped_locked": False,
    }
    assert adapter_calls == ["carrefour"]

    with get_db(isolated_db_path) as conn:
        watchlist = {p["id"]: p for p in list_watchlist(conn)}
        assert watchlist[vtex_prod["id"]]["sku_links"][0]["latest_price"]["price"] == pytest.approx(23.90)
        assert watchlist[manual_prod["id"]]["sku_links"][0]["latest_price"]["price"] == pytest.approx(8.49)

        # Remove VTEX product -> manual-only watchlist must skip cleanly with 0 errors and 0 adapter calls
        delete_product(conn, int(vtex_prod["id"]))

    adapter_calls.clear()
    manual_only_summary = asyncio.run(run_watchlist_scrape(adapter_factory=tracking_factory))
    assert manual_only_summary == {
        "status": "ok",
        "scraped": 0,
        "in_stock": 0,
        "errors": 0,
        "skipped_locked": False,
    }
    assert adapter_calls == []

