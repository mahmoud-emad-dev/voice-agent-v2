"""Keeping a commerce site's local catalog in step with its backend, and serving it.

The backend (WooCommerce) is the authority; the local catalog in PostgreSQL is a read model
for search and filters (docs/adr/0008-catalog-sync.md). Four ways keep it current:

- full: every published product; local products the backend no longer publishes go inactive.
- poll: products modified since the cursor (minus an overlap for clock skew and writes that
  commit late), whatever their status, every few minutes. The cursor moves only in the
  transaction that stores what was read.
- reconcile: the backend's list of published ids and modification times against the local
  one; what differs is read again, what is gone goes inactive. It repairs what polling cannot
  see (deletions) and what webhooks missed.
- webhooks: a verified delivery only names a product; the processor reads that product again
  from the backend (the body is never trusted) and stores it with the delivery marked done,
  in one transaction.

Serving: each process holds, per site, a CatalogService and its retrievers built from one
snapshot version, and swaps both at once when the version moves (SiteCatalogs). Requests read
whichever pair is current; there is never a catalog of one version with an index of another.
Prices and stock in this catalog are snapshots: tools revalidate them against the backend.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

import structlog

from vagent.application.ports import (
    CatalogSnapshot,
    CatalogSource,
    CatalogStore,
    StateUnavailable,
    SyncRun,
)
from vagent.application.retrieval.service import SiteRetrieval
from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import (
    Brand,
    BrandWords,
    Catalog,
    Category,
    CategoryWords,
    Color,
    Localized,
    Product,
    Provenance,
    StockStatus,
    Variant,
    Vocabulary,
)
from vagent.domain.commerce import CommerceError, SyncedCategory, SyncedProduct
from vagent.domain.facts import FactBook
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site

logger = structlog.stdlib.get_logger("vagent.catalog")

# Polling reads this much before its cursor again: a product saved just before the last poll
# but committed after it is not lost. Re-reading is harmless (unchanged rows are not written).
POLL_OVERLAP = timedelta(minutes=2)
INBOX_BATCH = 20
INBOX_GIVE_UP = 5  # attempts; reconciliation repairs what a failed delivery left behind
SyncKind = Literal["full", "poll", "reconcile"]


class CatalogSync:
    """The sync of one site: reads from the backend, writes to the local catalog."""

    def __init__(
        self,
        store: CatalogStore,
        source: CatalogSource,
        scope: Scope,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._source = source
        self._scope = scope
        self._clock = clock

    async def full(self) -> SyncRun:
        return await self._run("full", self._full)

    async def poll(self) -> SyncRun:
        return await self._run("poll", self._poll)

    async def reconcile(self) -> SyncRun:
        return await self._run("reconcile", self._reconcile)

    async def process_inbox(self) -> SyncRun | None:
        """Process pending webhook deliveries; None when there were none."""
        items = await self._store.claim(self._scope, INBOX_BATCH)
        if not items:
            return None
        started, before = self._clock(), self._source.requests
        changed = removed = failed = 0
        version = None
        for item in items:
            try:
                product = await self._source.product(item.resource_id)
            except CommerceError as error:
                failed += 1
                give_up = item.attempts >= INBOX_GIVE_UP
                await self._store.release(self._scope, item.id, error.kind, give_up=give_up)
                continue
            # Deleted (None) or no longer published: not eligible any more.
            gone = (
                []
                if product and product.active
                else [product.external_id if product else item.resource_id]
            )
            change = await self._store.apply(
                self._scope,
                [product] if product is not None else [],
                removed=gone,
                inbox_done=[item.id],
            )
            changed, removed, version = (
                changed + change.changed,
                removed + change.removed,
                change.version,
            )
        run = SyncRun(
            kind="webhook",
            started_at=started,
            status="failed" if failed == len(items) else "ok",
            fetched=len(items) - failed,
            changed=changed,
            removed=removed,
            requests=self._source.requests - before,
            version=version,
            error=f"{failed} deliveries not processed" if failed else None,
        )
        await self._record(run)
        return run

    async def _full(self) -> SyncRun:
        categories = await self._source.categories()
        products = await self._source.products()
        known = await self._store.known(self._scope)
        published = {p.external_id for p in products if p.active}
        change = await self._store.apply(
            self._scope,
            products,
            categories=categories,
            removed=set(known) - published,
            cursor=_latest(products),
            mark="full",
        )
        return _ok("full", len(products), change.changed, change.removed, change.version)

    async def _poll(self) -> SyncRun:
        status = await self._store.status(self._scope)
        if status.cursor is None:
            return await self._full()  # nothing to poll from: start with the whole catalog
        since = (status.cursor - POLL_OVERLAP).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        products = await self._source.products(modified_after=since)
        change = await self._store.apply(
            self._scope,
            products,
            removed=[p.external_id for p in products if not p.active],
            cursor=_latest(products),
            mark="poll",
        )
        return _ok("poll", len(products), change.changed, change.removed, change.version)

    async def _reconcile(self) -> SyncRun:
        categories = await self._source.categories()
        listing = await self._source.listing()
        known = await self._store.known(self._scope)
        stale = [pid for pid, modified in listing.items() if known.get(pid, "") < modified]
        fetched: list[SyncedProduct] = []
        gone = set(known) - set(listing)
        for pid in stale:
            product = await self._source.product(pid)
            if product is None or not product.active:
                gone.add(pid)
            if product is not None:
                fetched.append(product)
        change = await self._store.apply(
            self._scope,
            fetched,
            # An empty answer is a shop glitch, not a shop without categories: keep the tree.
            categories=categories or None,
            removed=gone,
            mark="reconcile",
        )
        return _ok("reconcile", len(fetched), change.changed, change.removed, change.version)

    async def _run(self, kind: SyncKind, work: Callable[[], Awaitable[SyncRun]]) -> SyncRun:
        started, before, clock = self._clock(), self._source.requests, time.perf_counter()
        try:
            run = await work()
        except CommerceError as error:
            # Nothing was stored: the cursor and version stay where the last success left them.
            run = SyncRun(kind=kind, started_at=started, status="failed", error=error.kind)
        run = replace(run, started_at=started, requests=self._source.requests - before)
        await self._record(run)
        logger.info(
            "catalog.sync",
            kind=run.kind,
            site_id=self._scope.site_id,
            status=run.status,
            fetched=run.fetched,
            changed=run.changed,
            removed=run.removed,
            requests=run.requests,
            version=run.version,
            error=run.error,
            ms=round((time.perf_counter() - clock) * 1000),
        )
        return run

    async def _record(self, run: SyncRun) -> None:
        await self._store.record_run(self._scope, run)


def _ok(kind: SyncKind, fetched: int, changed: int, removed: int, version: int) -> SyncRun:
    return SyncRun(
        kind=kind,
        started_at=datetime.now(UTC),
        status="ok",
        fetched=fetched,
        changed=changed,
        removed=removed,
        version=version,
    )


def _latest(products: list[SyncedProduct]) -> datetime | None:
    if not products:
        return None
    latest = max(p.modified for p in products)
    return datetime.fromisoformat(latest).replace(tzinfo=UTC)


# ---- the read model as the application's catalog ------------------------------------------

_ARABIC = re.compile("[\u0600-\u06ff]")
_BEST_FIRST: tuple[StockStatus, ...] = ("instock", "onbackorder", "outofstock")


def bilingual(text: str) -> Localized:
    """ "English / عربي" (the shop's own convention) as both languages; otherwise the same
    text for both."""
    left, sep, right = text.partition(" / ")
    if sep and _ARABIC.search(right) and not _ARABIC.search(left):
        return Localized(en=left.strip(), ar=right.strip())
    return Localized(en=text, ar=text)


def option_slug(name: str) -> str:
    """An option's id from its name: "Black / أسود" -> black, "1 kg" -> 1-kg, "XL" -> xl."""
    english = bilingual(name).en
    return "-".join(re.findall(r"[a-z0-9]+", english.lower())) or english


def build_catalog(
    snapshot: CatalogSnapshot, site: Site, words: Vocabulary | None = None
) -> Catalog:
    """The local read model as the catalog the tools, filters and retrieval already use,
    with the site's vocabulary (Arabic names, aliases, what it does not sell) laid over it."""
    words = words or Vocabulary()
    colors: dict[str, Color] = {}
    products = []
    parent = {c.slug: c.parent for c in snapshot.categories}
    # In name order, a stable catalog order; ties in the default listing keep it.
    for record in sorted(snapshot.products, key=lambda p: p.name):
        product = _product(record, _deepest(record.categories, parent))
        if told := words.products.get(product.id):
            product = product.model_copy(
                update={
                    "short": told.short,
                    "description": told.description,
                    "must_know": told.must_know,
                }
            )
        for value in record.options.get("Color", ()) + record.options.get("color", ()):
            slug = option_slug(value)
            colors.setdefault(slug, Color(slug=slug, name=bilingual(value)))
        products.append(product)
    brands = sorted({b for p in snapshot.products for b in p.brands})
    return Catalog.model_validate(
        {
            "schema": 2,
            "source": f"commerce:{site.site_id}",
            "snapshot": datetime.now(UTC).date().isoformat(),
            "version": f"v{snapshot.version}",
            "currency": site.currency,
            "prices_include_vat": False,
            "notice": "synchronized copy; prices and stock are checked with the shop",
            "categories": [_category(c, words.categories.get(c.slug)) for c in snapshot.categories],
            "brands": [
                Brand(slug=b, name=b.replace("-", " ").title(), **_words(words.brands.get(b)))
                for b in brands
            ],
            "words": words.words,
            "other_brands": words.other_brands,
            "other_categories": words.other_categories,
            "colors": list(colors.values()),
            "products": products,
        }
    )


def _category(c: SyncedCategory, words: CategoryWords | None) -> Category:
    name = bilingual(c.name)
    if words and words.ar and name.ar == name.en:  # the shop named it in English only
        name = Localized(en=name.en, ar=words.ar)
    return Category(slug=c.slug, parent=c.parent, name=name, aliases=words.aliases if words else [])


def _words(words: BrandWords | None) -> dict[str, list[str]]:
    return words.model_dump() if words else {}


def _deepest(categories: tuple[str, ...], parent: dict[str, str | None]) -> str:
    """The product's most specific category: WooCommerce lists a product's categories in its
    own order ("audio" before "audio-headphones"), and a filter on the subcategory must find
    it (a filter on the parent still does: CatalogService.in_category walks down)."""
    ancestors = set()
    for slug in categories:
        up = parent.get(slug)
        while up and up not in ancestors:
            ancestors.add(up)
            up = parent.get(up)
    return next((c for c in categories if c not in ancestors), categories[0] if categories else "")


def _product(p: SyncedProduct, category: str) -> Product:
    pid = (p.sku or f"WC-{p.external_id}").upper()
    variants = [
        Variant(
            sku=v.sku or f"{pid}-{v.external_id}",
            options={a.lower(): option_slug(o) for a, o in v.options.items()},
            price=v.price,
            regular_price=v.regular_price,
            stock_status=v.stock_status,
            stock_quantity=v.stock_quantity,
            external_id=v.external_id,
        )
        for v in p.variants
        if v.active
    ]
    price, price_max, regular = p.price, p.price, p.regular_price
    status: StockStatus = p.stock_status
    quantity = p.stock_quantity
    if variants:
        cheapest = min(variants, key=lambda v: v.price)
        price, regular = cheapest.price, cheapest.regular_price
        price_max = max(v.price for v in variants)
        statuses = {v.stock_status for v in variants}
        status = next(s for s in _BEST_FIRST if s in statuses)
        counts = [v.stock_quantity for v in variants]
        quantity = None if None in counts else sum(c for c in counts if c is not None)
    name = bilingual(p.name)
    short = p.short_description or p.description
    return Product(
        id=pid,
        slug=p.slug,
        name=name,
        brand=p.brands[0] if p.brands else "",
        category=category,
        categories=list(p.categories),
        price=price,
        price_max=price_max,
        regular_price=max(regular, price),
        stock_status=status,
        stock_quantity=quantity,
        colors=[option_slug(o) for o in p.options.get("Color", ()) + p.options.get("color", ())],
        options={a.lower(): [option_slug(o) for o in values] for a, values in p.options.items()},
        variants=variants,
        short=Localized(en=short, ar=short),
        description=Localized(en=p.description, ar=p.description),
        features=[],
        key_specs=[],
        specs={},
        compat=[],
        fixture_tags=list(p.tags),
        rating=p.rating,
        rating_count=p.rating_count,
        # A shop has no curated rank: the default listing follows its own featured flag
        # and ratings. (The name-order index used here put a listing in reverse
        # alphabetical order: a request for phones led with Xiaomi.)
        rank=0,
        featured=p.featured,
        date=p.created,
        warranty_months=0,
        shipping_class="",
        image=p.image,
        aliases=[name.ar] if name.ar != name.en else [],
        provenance=Provenance(
            source="woocommerce",
            source_id=p.external_id,
            source_url=p.permalink,
            licence=None,
        ),
        external_id=p.external_id,
    )


# ---- serving the current version ------------------------------------------------------------


class FactSource(Protocol):
    """Where the sites' fact books come from; `stamp` moves when a site's book does."""

    def stamp(self, site_id: str) -> int | None: ...

    def read(self, site_id: str) -> FactBook | None: ...


BuildRetrieval = Callable[[str, CatalogService], Awaitable[SiteRetrieval | None]]


class SiteCatalogs:
    """The catalog and retrievers every request of a commerce site reads, swapped together
    when the site's local catalog changes version.

    `catalogs` and `retrieval` are the same mappings the turn service reads; an entry is
    replaced in one step, with no await between the two, so a turn never pairs a catalog of
    one version with an index of another.
    """

    def __init__(
        self,
        store: CatalogStore,
        sites: Mapping[str, Site],
        catalogs: MutableMapping[str, CatalogService],
        retrieval: MutableMapping[str, SiteRetrieval],
        build: BuildRetrieval,
        vocabularies: Mapping[str, Vocabulary] | None = None,
        facts: FactSource | None = None,
    ) -> None:
        self._store = store
        self._words = vocabularies or {}
        self._sites = {sid: s for sid, s in sites.items() if s.commerce is not None}
        self._catalogs = catalogs
        self._retrieval = retrieval
        self._build = build
        self._facts = facts
        self.versions: dict[str, int] = {}
        self._stamps: dict[str, int | None] = {}  # each loaded fact book's file stamp
        self.wake = asyncio.Event()  # set by the webhook processor after it changed something

    @property
    def site_ids(self) -> list[str]:
        return list(self._sites)

    async def refresh(self, site_id: str) -> bool:
        """Load the site's catalog again if its version moved; True when it was swapped."""
        site = self._sites[site_id]
        scope = Scope(tenant_id=site.tenant_id, site_id=site_id)
        status = await self._store.status(scope)
        stamp = self._facts.stamp(site_id) if self._facts else None
        same = (status.version, stamp) == (self.versions.get(site_id), self._stamps.get(site_id))
        if site_id in self._catalogs and same:
            return False
        started = time.perf_counter()
        snapshot = await self._store.snapshot(scope)
        words, facts = self._words.get(site_id), self._facts

        def build() -> CatalogService:
            book = facts.read(site_id) if facts else None
            return CatalogService(build_catalog(snapshot, site, words), book)

        # In a thread: indexing a large catalog takes seconds, and conversations go on.
        catalog = await asyncio.to_thread(build)
        retrieval = await self._build(site_id, catalog)
        self._catalogs[site_id] = catalog
        if retrieval is None:
            self._retrieval.pop(site_id, None)
        else:
            self._retrieval[site_id] = retrieval
        self.versions[site_id] = snapshot.version
        self._stamps[site_id] = stamp
        logger.info(
            "catalog.loaded",
            site_id=site_id,
            version=snapshot.version,
            facts=catalog.facts.revision,
            products=len(snapshot.products),
            ms=round((time.perf_counter() - started) * 1000),
        )
        return True

    async def refresh_all(self) -> None:
        for site_id in self._sites:
            try:
                await self.refresh(site_id)
            except StateUnavailable:
                # Keep serving the version already loaded; the next round tries again.
                logger.warning("catalog refresh postponed", site_id=site_id)
            except Exception as error:
                # An embedding outage, a row the catalog refuses: the same. One site's failure
                # must neither stop the refresh loop nor the other sites' refresh.
                logger.exception(
                    "catalog refresh failed", site_id=site_id, error=type(error).__name__
                )

    async def run(self, interval_s: float) -> None:
        """Refresh every `interval_s`, or at once when woken."""
        while True:
            try:
                async with asyncio.timeout(interval_s):
                    await self.wake.wait()
            except TimeoutError:
                pass
            self.wake.clear()
            await self.refresh_all()


class InboxProcessor:
    """Processes a commerce site's webhook deliveries soon after they arrive, in the API
    process: one drain per site at a time; a nudge during a drain makes it look again.
    Deliveries it cannot finish stay in the inbox for the next nudge or the timer."""

    def __init__(self, syncs: Mapping[str, CatalogSync], on_change: Callable[[], None]) -> None:
        self._syncs = syncs
        self._on_change = on_change
        self._running: dict[str, asyncio.Task[None]] = {}
        self._again: set[str] = set()

    def nudge(self, site_id: str) -> None:
        if site_id not in self._syncs:
            return
        if site_id in self._running:
            self._again.add(site_id)
            return
        task = asyncio.create_task(self._drain(site_id))
        self._running[site_id] = task
        task.add_done_callback(lambda _: self._running.pop(site_id, None))

    async def _drain(self, site_id: str) -> None:
        sync = self._syncs[site_id]
        try:
            while True:
                self._again.discard(site_id)
                run = await sync.process_inbox()
                if run is not None and (run.changed or run.removed):
                    self._on_change()
                # Stop when the inbox is empty or failing, unless a nudge came meanwhile.
                if (run is None or run.status == "failed") and site_id not in self._again:
                    return
        except StateUnavailable:
            logger.warning("webhook processing postponed", site_id=site_id)

    async def aclose(self) -> None:
        for task in list(self._running.values()):
            task.cancel()
