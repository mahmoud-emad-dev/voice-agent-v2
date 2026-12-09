"""The local catalog follows the backend: full sync, poll, webhooks, reconciliation.

PostgreSQL is real; the backend is a scripted CatalogSource (and, when VAGENT_TEST_WOO_* is
set, the hosted WooCommerce test store for a full sync). What is checked: the catalog
matches the backend after each way of syncing, repeating changes nothing, the cursor never
runs ahead of the rows, a failed apply leaves nothing behind, and one site's catalog never
shows in another's.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import LIVE_WOO, Postgres, needs_postgres, register_tenants
from vagent.adapters.outbound.commerce.woocommerce import WooCatalog, WooClient, WooConnection
from vagent.adapters.outbound.fact_files import FactFiles
from vagent.adapters.outbound.postgres.catalog_store import PostgresCatalogStore
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.application.catalog_sync import CatalogSync, SiteCatalogs, bilingual, build_catalog
from vagent.application.services.catalog import CatalogService, ProductQuery
from vagent.application.services.facts import build_book
from vagent.config import DatabaseSettings
from vagent.domain.commerce import CommerceError, SyncedCategory, SyncedProduct, SyncedVariant
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site

pytestmark = [pytest.mark.anyio, needs_postgres]

A = Scope(tenant_id="shop-a", site_id="woo-a")
B = Scope(tenant_id="shop-b", site_id="woo-b")


def product(pid: str, modified: str = "2026-11-01T10:00:00", **changes: object) -> SyncedProduct:
    base = SyncedProduct(
        external_id=pid,
        sku=f"SKU-{pid}",
        slug=f"p-{pid}",
        name=f"Product {pid} / منتج {pid}",
        kind="simple",
        active=True,
        categories=("audio",),
        price=100,
        regular_price=100,
        stock_quantity=5,
        modified=modified,
    )
    return base.model_copy(update=changes)


BLACK, WHITE = "Black / أسود", "White / أبيض"
TEE = product(
    "30",
    kind="variable",
    name="Tee",
    categories=("clothing",),
    options={"Color": (BLACK, WHITE), "Size": ("M", "XL")},
    variants=(
        SyncedVariant(external_id="31", sku="TEE-B-M", options={"Color": BLACK, "Size": "M"},
                      price=350, regular_price=350, stock_status="instock", stock_quantity=4),
        SyncedVariant(external_id="32", sku="TEE-W-XL", options={"Color": WHITE, "Size": "XL"},
                      price=399, regular_price=399, stock_status="outofstock", stock_quantity=0),
    ),
)  # fmt: skip
CATEGORIES = [
    SyncedCategory(external_id="1", slug="audio", name="Audio / صوتيات", parent=None),
    SyncedCategory(external_id="2", slug="clothing", name="Clothing / ملابس", parent=None),
]


class Source:
    """A backend whose catalog the test edits; counts requests like an adapter."""

    def __init__(self, products: list[SyncedProduct]) -> None:
        self.catalog = {p.external_id: p for p in products}
        self.requests = 0
        self.fail: CommerceError | None = None
        self.tree = CATEGORIES

    def _call(self) -> None:
        self.requests += 1
        if self.fail:
            raise self.fail

    async def categories(self) -> list[SyncedCategory]:
        self._call()
        return self.tree

    async def products(self, modified_after: str | None = None) -> list[SyncedProduct]:
        self._call()
        if modified_after is None:
            return [p for p in self.catalog.values() if p.active]
        return [p for p in self.catalog.values() if p.modified > modified_after]

    async def product(self, external_id: str) -> SyncedProduct | None:
        self._call()
        return self.catalog.get(external_id)

    async def listing(self) -> dict[str, str]:
        self._call()
        return {p.external_id: p.modified for p in self.catalog.values() if p.active}

    async def aclose(self) -> None:
        return None


@asynccontextmanager
async def catalog_store(db: Postgres) -> AsyncIterator[tuple[PostgresCatalogStore, AsyncEngine]]:
    register_tenants(db, (A.tenant_id, A.site_id), (B.tenant_id, B.site_id))
    engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
    try:
        yield PostgresCatalogStore(engine), engine
    finally:
        await engine.dispose()


async def test_a_full_sync_copies_the_catalog_and_repeating_it_changes_nothing(
    postgres: Postgres,
) -> None:
    source = Source([product("10"), product("11"), TEE])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)

        first = await sync.full()
        second = await sync.full()

        snapshot = await store.snapshot(A)
        assert first.status == "ok" and first.changed == 3 and first.version == 1
        assert second.changed == 0 and second.version == 1  # nothing new: same version
        assert sorted(p.external_id for p in snapshot.products) == ["10", "11", "30"]
        tee = next(p for p in snapshot.products if p.external_id == "30")
        assert [v.sku for v in tee.variants] == ["TEE-B-M", "TEE-W-XL"]
        assert [c.slug for c in snapshot.categories] == ["audio", "clothing"]
        status = await store.status(A)
        assert status.cursor is not None and status.full_sync_at is not None
    owner = create_engine(postgres.owner_url)
    with owner.connect() as db:
        rows = db.execute(text("SELECT count(*) FROM catalog_products")).scalar()
        runs = db.execute(text("SELECT count(*) FROM sync_runs WHERE status = 'ok'")).scalar()
    owner.dispose()
    assert rows == 3 and runs == 2  # no duplicates; each run recorded


async def test_a_poll_reads_changes_after_the_cursor_and_moves_it(postgres: Postgres) -> None:
    source = Source([product("10"), TEE])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        source.catalog["10"] = product("10", "2026-11-02T08:00:00", price=120)
        source.catalog["30"] = TEE.model_copy(
            update={
                "modified": "2026-11-02T09:00:00",
                "variants": (TEE.variants[0].model_copy(update={"price": 330}), TEE.variants[1]),
            }
        )

        run = await sync.poll()

        snapshot = await store.snapshot(A)
        by_id = {p.external_id: p for p in snapshot.products}
        assert run.changed == 2 and run.version == 2
        assert by_id["10"].price == 120
        assert by_id["30"].variants[0].price == 330  # a variation change reaches the copy
        assert (await store.status(A)).cursor.isoformat().startswith("2026-11-02T09:00:00")  # type: ignore[union-attr]


async def test_an_unpublished_product_leaves_search_and_comes_back_with_its_identity(
    postgres: Postgres,
) -> None:
    source = Source([product("10"), product("11")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        source.catalog["11"] = product("11", "2026-11-03T08:00:00", active=False)

        await sync.poll()
        hidden = await store.snapshot(A)
        source.catalog["11"] = product("11", "2026-11-04T08:00:00")
        await sync.poll()
        back = await store.snapshot(A)

    assert [p.external_id for p in hidden.products] == ["10"]
    assert [p.external_id for p in back.products] == ["10", "11"]


async def test_a_webhook_delivery_is_stored_once_and_processed_from_the_backend(
    postgres: Postgres,
) -> None:
    source = Source([product("10")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        source.catalog["10"] = product("10", "2026-11-05T08:00:00", price=90, stock_quantity=0,
                                       stock_status="outofstock")  # fmt: skip

        first = await store.receive(A, "d" * 32, "product.updated", "10")
        again = await store.receive(A, "d" * 32, "product.updated", "10")
        run = await sync.process_inbox()
        nothing = await sync.process_inbox()

        snapshot = await store.snapshot(A)
    assert (first, again) == (True, False)  # the same delivery twice: one inbox row
    assert run is not None and run.changed == 1
    assert nothing is None  # done deliveries are not processed again
    assert snapshot.products[0].price == 90 and snapshot.products[0].stock_status == "outofstock"


async def test_a_delivery_for_a_deleted_product_removes_it(postgres: Postgres) -> None:
    source = Source([product("10"), product("11")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        del source.catalog["11"]

        await store.receive(A, "e" * 32, "product.deleted", "11")
        await sync.process_inbox()

        assert [p.external_id for p in (await store.snapshot(A)).products] == ["10"]


async def test_reconciliation_repairs_what_webhooks_and_polling_missed(postgres: Postgres) -> None:
    source = Source([product("10"), product("11"), product("12")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        # A change whose webhook was lost, with a modification time the cursor already passed,
        # and a deletion (polling cannot see either).
        source.catalog["10"] = product("10", "2026-11-01T10:00:05", price=75)
        del source.catalog["12"]

        run = await sync.reconcile()

        by_id = {p.external_id: p for p in (await store.snapshot(A)).products}
    assert run.fetched == 1 and run.removed == 1
    assert by_id["10"].price == 75 and "12" not in by_id


async def test_an_older_copy_never_replaces_a_newer_one(postgres: Postgres) -> None:
    async with catalog_store(postgres) as (store, _):
        await store.apply(A, [product("10", "2026-11-05T08:00:00", price=90)])

        change = await store.apply(A, [product("10", "2026-11-04T08:00:00", price=100)])

        assert change.changed == 0
        assert (await store.snapshot(A)).products[0].price == 90


async def test_a_failed_apply_leaves_rows_version_and_cursor_as_they_were(
    postgres: Postgres,
) -> None:
    from datetime import UTC, datetime

    async with catalog_store(postgres) as (store, _):
        await store.apply(A, [product("10")], cursor=datetime(2026, 11, 1, tzinfo=UTC))
        before = await store.status(A)
        clash = product("11", sku="SKU-10")  # a second product with the same SKU

        with pytest.raises(IntegrityError):
            await store.apply(
                A, [product("12"), clash], cursor=datetime(2026, 12, 1, tzinfo=UTC), mark="poll"
            )

        after = await store.status(A)
        assert (after.version, after.cursor) == (before.version, before.cursor)
        assert [p.external_id for p in (await store.snapshot(A)).products] == ["10"]


async def test_a_backend_failure_is_a_failed_run_that_moves_nothing(postgres: Postgres) -> None:
    source = Source([product("10")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        before = await store.status(A)
        source.fail = CommerceError("unavailable", "status 503")

        run = await sync.poll()

        assert run.status == "failed" and run.error == "unavailable"
        assert await store.status(A) == before


async def test_one_sites_catalog_never_shows_in_anothers(postgres: Postgres) -> None:
    async with catalog_store(postgres) as (store, _):
        await CatalogSync(store, Source([product("10")]), A).full()

        assert (await store.snapshot(B)).products == []
        assert await store.known(B) == {}
        await store.receive(A, "f" * 32, "product.updated", "10")
        assert await store.claim(B, 10) == []  # nor its webhook deliveries
    owner = create_engine(postgres.app_url)
    with owner.connect() as db:  # the service role without a scope sees no catalog rows
        assert db.execute(text("SELECT count(*) FROM catalog_products")).scalar() == 0
    owner.dispose()


async def test_concurrent_processors_never_take_the_same_delivery(postgres: Postgres) -> None:
    import asyncio

    async with catalog_store(postgres) as (store, _):
        for n in range(6):
            await store.receive(A, f"{n:032d}", "product.updated", "10")

        first, second = await asyncio.gather(store.claim(A, 4), store.claim(A, 4))

        ids = [i.id for i in first + second]
        assert len(ids) == 6 and len(set(ids)) == 6


# ---- the read model as the application's catalog --------------------------------------------

SITE = Site(
    site_id="woo-a",
    tenant_id="shop-a",
    name="Shop",
    kind="shop",
    country="EG",
    currency="EGP",
    primary_language="ar",
    tone="kind",
    capabilities=["help"],
    commerce={"provider": "woocommerce", "home_url": "https://shop.example", "credentials": "x"},
    allowed_origins=["https://shop.example"],
)


async def test_the_synchronized_catalog_is_the_catalog_the_tools_already_use(
    postgres: Postgres,
) -> None:
    source = Source([product("10"), TEE])
    async with catalog_store(postgres) as (store, _):
        await CatalogSync(store, source, A).full()
        catalog = CatalogService(build_catalog(await store.snapshot(A), SITE))

    tee = catalog.get("SKU-30")
    assert tee.options == {"color": ["black", "white"], "size": ["m", "xl"]}
    assert (tee.price, tee.price_max, tee.stock_status) == (350, 399, "instock")
    assert tee.variants[1].options == {"color": "white", "size": "xl"}
    assert catalog.get("SKU-10").name.ar == "منتج 10"
    assert catalog.color_name("black", "ar") == "أسود"
    assert catalog.search(ProductQuery(category="clothing")).total == 1


def test_shop_names_in_two_languages_are_split() -> None:
    assert bilingual("Audio / صوتيات").en == "Audio"
    assert bilingual("Audio / صوتيات").ar == "صوتيات"
    assert bilingual("AC/DC Cable").ar == "AC/DC Cable"


async def test_serving_swaps_catalog_and_index_together_when_the_version_moves(
    postgres: Postgres,
) -> None:
    source = Source([product("10")])
    built: list[str] = []

    async def build(site_id: str, catalog: CatalogService) -> None:
        built.append(catalog.catalog.version)
        return None

    async with catalog_store(postgres) as (store, _):
        catalogs: dict[str, CatalogService] = {}
        serving = SiteCatalogs(store, {"woo-a": SITE}, catalogs, {}, build)
        sync = CatalogSync(store, source, A)
        await sync.full()

        await serving.refresh_all()
        unchanged = await serving.refresh("woo-a")
        source.catalog["11"] = product("11", "2026-11-06T08:00:00")
        await sync.poll()
        moved = await serving.refresh("woo-a")

    assert (unchanged, moved) == (False, True)
    assert built == ["v1", "v2"]  # one index build per version, none for an unchanged one
    assert len(catalogs["woo-a"].catalog.products) == 2


@pytest.mark.skipif(not LIVE_WOO, reason="VAGENT_TEST_WOO_* not set: no hosted test store")
async def test_the_hosted_store_syncs_completely_and_repeatably(postgres: Postgres) -> None:
    secrets = Path(LIVE_WOO["SECRETS"])
    connection = WooConnection(
        base_url=LIVE_WOO["BASE_URL"],
        home_url=LIVE_WOO["HOME_URL"],
        consumer_key=(secrets / "rest-read-consumer-key").read_text().strip(),
        consumer_secret=(secrets / "rest-read-consumer-secret").read_text().strip(),
    )
    source = WooCatalog(WooClient(connection))
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        first = await sync.full()
        second = await sync.full()
        polled = await sync.poll()
        catalog = CatalogService(build_catalog(await store.snapshot(A), SITE))
    await source.aclose()

    assert first.status == "ok" and first.fetched >= 16
    assert second.changed == 0 and polled.changed == 0  # idempotent
    tee = catalog.get("CLO-TEE")
    assert len(tee.variants) == 12 and set(tee.options["size"]) == {"s", "m", "l", "xl"}
    assert first.requests == 7  # categories, one product page, one per variable product


async def test_old_sync_runs_and_finished_deliveries_are_pruned_waiting_ones_kept(
    postgres: Postgres,
) -> None:
    from vagent.adapters.outbound.postgres.retention import prune_state

    async with catalog_store(postgres) as (store, engine):
        sync = CatalogSync(store, Source([product("10")]), A)
        await sync.full()
        for n in range(3):
            await store.receive(A, f"{n:032d}", "product.updated", "10")
        await sync.process_inbox()  # all three done
        await store.receive(A, "9" * 32, "product.updated", "10")  # still waiting
        owner = create_engine(postgres.owner_url)
        with owner.begin() as db:
            db.execute(text("UPDATE sync_runs SET finished_at = now() - interval '40 days'"))
            db.execute(text("UPDATE webhook_inbox SET received_at = now() - interval '40 days'"))
        owner.dispose()

        result = await prune_state(engine, visitor_days=30, log_days=30)

        assert result.sync_records == 2 + 3  # the full and webhook runs, three done deliveries
        assert [i.resource_id for i in await store.claim(A, 10)] == ["10"]


async def test_a_product_hidden_by_reconcile_comes_back_when_published_again(
    postgres: Postgres,
) -> None:
    source = Source([product("10"), product("11")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        source.catalog.pop("11")  # left the published listing
        await sync.reconcile()
        source.catalog["11"] = product("11", "2026-11-05T08:00:00")  # back, same content
        await sync.poll()
        back = await store.snapshot(A)
    assert [p.external_id for p in back.products] == ["10", "11"]


async def test_woocommerce_delivery_ids_dedupe_per_product_and_retries_change_nothing(
    postgres: Postgres,
) -> None:
    # Woo's delivery id is per webhook and second: two products saved in one second share it,
    # and a retry of one delivery comes with a new id.
    source = Source([product("10"), product("11")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        source.catalog["10"] = product("10", "2026-11-05T08:00:00", price=90)
        source.catalog["11"] = product("11", "2026-11-05T08:00:00", price=91)

        both = [await store.receive(A, "s" * 32, "product.updated", pid) for pid in ("10", "11")]
        first = await sync.process_inbox()
        await store.receive(A, "r" * 32, "product.updated", "10")  # the store retrying
        retry = await sync.process_inbox()

        by_id = {p.external_id: p.price for p in (await store.snapshot(A)).products}
    assert both == [True, True]
    assert first is not None and first.changed == 2 and first.version == 3  # one per delivery
    assert retry is not None and retry.changed == 0 and retry.version == 3
    assert by_id == {"10": 90, "11": 91}


async def test_a_failed_refresh_keeps_the_loaded_catalog_and_the_next_round_retries(
    postgres: Postgres,
) -> None:
    source = Source([product("10")])
    calls: list[int] = []

    async def build(site_id: str, catalog: CatalogService) -> None:
        calls.append(catalog.catalog.version)  # type: ignore[arg-type]
        if len(calls) == 2:
            raise RuntimeError("embedding service down")

    async with catalog_store(postgres) as (store, _):
        catalogs: dict[str, CatalogService] = {}
        serving = SiteCatalogs(store, {"woo-a": SITE}, catalogs, {}, build)
        sync = CatalogSync(store, source, A)
        await sync.full()
        await serving.refresh_all()
        source.catalog["11"] = product("11", "2026-11-06T08:00:00")
        await sync.poll()

        await serving.refresh_all()  # fails: the version 1 catalog stays
        kept = len(catalogs["woo-a"].catalog.products)
        await serving.refresh_all()  # works

    assert kept == 1 and len(catalogs["woo-a"].catalog.products) == 2
    assert serving.versions["woo-a"] == 2


async def test_a_new_fact_book_is_served_without_a_new_catalog_version(
    postgres: Postgres, tmp_path: Path
) -> None:
    path = tmp_path / "facts.json"
    async with catalog_store(postgres) as (store, _):
        await CatalogSync(store, Source([product("10")]), A).full()
        catalogs: dict[str, CatalogService] = {}

        async def no_retrieval(site_id: str, catalog: CatalogService) -> None:
            return None

        serving = SiteCatalogs(
            store, {A.site_id: SITE}, catalogs, {}, no_retrieval, facts=FactFiles({A.site_id: path})
        )
        await serving.refresh(A.site_id)
        assert catalogs[A.site_id].facts.get("SKU-10", "ram") == []
        page = {"sku": "SKU-10", "specs": [["RAM", "", "8GB", ""]]}
        path.write_text(build_book(A.site_id, [page], {"SKU-10"}).model_dump_json())
        assert await serving.refresh(A.site_id)
        assert catalogs[A.site_id].facts.get("SKU-10", "ram")[0].number == 8
        assert not await serving.refresh(A.site_id)


async def test_an_empty_category_answer_at_reconcile_keeps_the_tree(postgres: Postgres) -> None:
    source = Source([product("10")])
    async with catalog_store(postgres) as (store, _):
        sync = CatalogSync(store, source, A)
        await sync.full()
        before = await store.snapshot(A)
        source.tree = []
        assert (await sync.reconcile()).status == "ok"
        after = await store.snapshot(A)
    assert after.categories == before.categories and before.categories
    assert after.version == before.version
