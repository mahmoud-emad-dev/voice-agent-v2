"""The local catalog of a commerce site in PostgreSQL (CatalogStore), with its sync state and
webhook inbox.

Atomicity (docs/adr/0008-catalog-sync.md): a site's `catalog_state` row is locked by every
apply, so applies of one site run one after another, and rows, version, cursor and inbox
marks change in one transaction. A snapshot holds a share lock on the same row while it
reads, so it sees one whole version, never half of an apply. Only products whose content
changed are written (a content hash per product), so a poll that finds nothing new writes
one row.
"""

import hashlib
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vagent.adapters.outbound.postgres.schema import (
    catalog_categories,
    catalog_products,
    catalog_state,
    catalog_variants,
    sync_runs,
    webhook_inbox,
)
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.application.ports import (
    CatalogChange,
    CatalogSnapshot,
    CatalogStatus,
    InboxItem,
    SyncMark,
    SyncRun,
)
from vagent.domain.commerce import SyncedCategory, SyncedProduct, SyncedVariant
from vagent.domain.sessions import Scope

# A delivery claimed this long ago by a processor that never finished is taken again.
STALE_CLAIM = "5 minutes"
CHUNK = 500
_MARKS = {"full": "full_sync_at", "poll": "poll_at", "reconcile": "reconcile_at"}


def content_hash(product: SyncedProduct) -> str:
    """Of everything synced for the product except its modification time."""
    raw = product.model_dump_json(exclude={"modified"})
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _utc(iso: str) -> datetime:
    when = datetime.fromisoformat(iso)
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


class PostgresCatalogStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def status(self, scope: Scope) -> CatalogStatus:
        async with scoped(self._engine, scope) as db:
            row = (
                await db.execute(select(catalog_state).where(_site(catalog_state, scope)))
            ).first()
        if row is None:
            return CatalogStatus(version=0, cursor=None, full_sync_at=None, reconcile_at=None)
        return CatalogStatus(row.version, row.cursor, row.full_sync_at, row.reconcile_at)

    async def apply(
        self,
        scope: Scope,
        products: Sequence[SyncedProduct],
        *,
        categories: Sequence[SyncedCategory] | None = None,
        removed: Collection[str] = (),
        cursor: datetime | None = None,
        mark: SyncMark | None = None,
        inbox_done: Sequence[int] = (),
    ) -> CatalogChange:
        owner = {"tenant_id": scope.tenant_id, "site_id": scope.site_id}
        async with scoped(self._engine, scope) as db:
            await db.execute(
                pg_insert(catalog_state).values(**owner, version=0).on_conflict_do_nothing()
            )
            state = (
                await db.execute(
                    select(catalog_state).where(_site(catalog_state, scope)).with_for_update()
                )
            ).one()
            changed = await self._write_products(db, scope, products)
            gone = await db.execute(
                update(catalog_products)
                .where(
                    _site(catalog_products, scope),
                    catalog_products.c.external_id.in_(list(removed)),
                    catalog_products.c.active,
                )
                # The hash goes too: the same content published again must be written back
                # as active, not skipped as unchanged.
                .values(active=False, content_hash="", synced_at=func.now())
                .returning(catalog_products.c.external_id)
            )
            removed_count = len(gone.all())
            categories_changed = categories is not None and await self._write_categories(
                db, scope, categories
            )
            version = state.version + (1 if changed or removed_count or categories_changed else 0)
            values: dict[str, Any] = {"version": version, "updated_at": func.now()}
            if cursor is not None and (state.cursor is None or cursor > state.cursor):
                values["cursor"] = cursor
            if mark is not None:
                values[_MARKS[mark]] = func.now()
            await db.execute(
                update(catalog_state).where(_site(catalog_state, scope)).values(values)
            )
            if inbox_done:
                await db.execute(
                    update(webhook_inbox)
                    .where(_site(webhook_inbox, scope), webhook_inbox.c.id.in_(list(inbox_done)))
                    .values(status="done", processed_at=func.now(), error=None)
                )
        return CatalogChange(changed=changed, removed=removed_count, version=version)

    async def _write_products(
        self, db: AsyncConnection, scope: Scope, products: Sequence[SyncedProduct]
    ) -> int:
        if not products:
            return 0
        ids = [p.external_id for p in products]
        c = catalog_products.c
        rows = await db.execute(
            select(c.external_id, c.content_hash, c.source_modified).where(
                _site(catalog_products, scope), c.external_id.in_(ids)
            )
        )
        existing = {r.external_id: (r.content_hash, r.source_modified) for r in rows}
        fresh: list[SyncedProduct] = []
        touched: list[tuple[str, datetime]] = []
        for product in products:
            modified, digest = _utc(product.modified), content_hash(product)
            old = existing.get(product.external_id)
            if old is not None and old[1] > modified:
                continue  # an older copy than the one stored (a slower reader): never over it
            if old is not None and old[0] == digest:
                if modified > old[1]:
                    touched.append((product.external_id, modified))
                continue
            fresh.append(product)
        for external_id, modified in touched:  # same content, newer stamp: keep the stamp only
            await db.execute(
                update(catalog_products)
                .where(_site(catalog_products, scope), c.external_id == external_id)
                .values(source_modified=modified)
            )
        if not fresh:
            return 0
        owner = {"tenant_id": scope.tenant_id, "site_id": scope.site_id}
        rows_in = [{**owner, **_product_row(p)} for p in fresh]
        keys = ["tenant_id", "site_id", "external_id"]
        # In chunks: one statement carries at most 65535 parameters (about 27 per product).
        for start in range(0, len(rows_in), CHUNK):
            statement = pg_insert(catalog_products).values(rows_in[start : start + CHUNK])
            await db.execute(
                statement.on_conflict_do_update(
                    index_elements=keys,
                    set_={k: statement.excluded[k] for k in rows_in[0] if k not in keys},
                )
            )
        fresh_ids = [p.external_id for p in fresh]
        await db.execute(
            delete(catalog_variants).where(
                _site(catalog_variants, scope),
                catalog_variants.c.product_external_id.in_(fresh_ids),
            )
        )
        variants = [
            {**owner, "product_external_id": p.external_id, **_variant_row(v)}
            for p in fresh
            for v in p.variants
        ]
        if variants:
            await db.execute(insert(catalog_variants), variants)
        return len(fresh)

    async def _write_categories(
        self, db: AsyncConnection, scope: Scope, categories: Sequence[SyncedCategory]
    ) -> bool:
        c = catalog_categories.c
        rows = await db.execute(
            select(c.external_id, c.slug, c.name, c.parent).where(_site(catalog_categories, scope))
        )
        now = {(r.external_id, r.slug, r.name, r.parent) for r in rows}
        wanted = {(x.external_id, x.slug, x.name, x.parent) for x in categories}
        if now == wanted:
            return False
        owner = {"tenant_id": scope.tenant_id, "site_id": scope.site_id}
        await db.execute(delete(catalog_categories).where(_site(catalog_categories, scope)))
        if categories:
            await db.execute(
                insert(catalog_categories), [{**owner, **x.model_dump()} for x in categories]
            )
        return True

    async def snapshot(self, scope: Scope) -> CatalogSnapshot:
        async with scoped(self._engine, scope) as db:
            # Shared with readers, exclusive of applies: the reads below see one version.
            state = (
                await db.execute(
                    select(catalog_state.c.version)
                    .where(_site(catalog_state, scope))
                    .with_for_update(read=True)
                )
            ).first()
            products = (
                await db.execute(
                    select(catalog_products)
                    .where(_site(catalog_products, scope), catalog_products.c.active)
                    .order_by(catalog_products.c.external_id)
                )
            ).all()
            variants = (
                await db.execute(
                    select(catalog_variants)
                    .where(_site(catalog_variants, scope), catalog_variants.c.active)
                    .order_by(catalog_variants.c.external_id)
                )
            ).all()
            categories = (
                await db.execute(
                    select(catalog_categories)
                    .where(_site(catalog_categories, scope))
                    .order_by(catalog_categories.c.external_id)
                )
            ).all()
        by_product: dict[str, list[SyncedVariant]] = {}
        for v in variants:
            by_product.setdefault(v.product_external_id, []).append(_variant(v))
        return CatalogSnapshot(
            version=state.version if state else 0,
            products=[_product(p, by_product.get(p.external_id, [])) for p in products],
            categories=[
                SyncedCategory(external_id=c.external_id, slug=c.slug, name=c.name, parent=c.parent)
                for c in categories
            ],
        )

    async def known(self, scope: Scope) -> dict[str, str]:
        c = catalog_products.c
        async with scoped(self._engine, scope) as db:
            rows = await db.execute(
                select(c.external_id, c.source_modified).where(
                    _site(catalog_products, scope), c.active
                )
            )
            return {r.external_id: _iso(r.source_modified) for r in rows}

    async def record_run(self, scope: Scope, run: SyncRun) -> None:
        async with scoped(self._engine, scope) as db:
            await db.execute(
                insert(sync_runs).values(
                    tenant_id=scope.tenant_id,
                    site_id=scope.site_id,
                    kind=run.kind,
                    started_at=run.started_at,
                    status=run.status,
                    fetched=run.fetched,
                    changed=run.changed,
                    removed=run.removed,
                    requests=run.requests,
                    version=run.version,
                    error=run.error,
                )
            )

    async def receive(self, scope: Scope, delivery_id: str, topic: str, resource_id: str) -> bool:
        async with scoped(self._engine, scope) as db:
            row = await db.execute(
                pg_insert(webhook_inbox)
                .values(
                    tenant_id=scope.tenant_id,
                    site_id=scope.site_id,
                    delivery_id=delivery_id,
                    topic=topic,
                    resource_id=resource_id,
                    status="pending",
                    attempts=0,
                )
                .on_conflict_do_nothing()
                .returning(webhook_inbox.c.id)
            )
            return row.first() is not None

    async def claim(self, scope: Scope, limit: int) -> list[InboxItem]:
        async with scoped(self._engine, scope) as db:
            rows = await db.execute(
                text(
                    "UPDATE webhook_inbox SET status = 'processing', attempts = attempts + 1,"
                    " claimed_at = now() WHERE id IN (SELECT id FROM webhook_inbox"
                    " WHERE tenant_id = :t AND site_id = :s AND (status = 'pending'"
                    " OR (status = 'processing'"
                    f" AND claimed_at < now() - interval '{STALE_CLAIM}'))"
                    " ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED)"
                    " RETURNING id, topic, resource_id, attempts"
                ),
                {"t": scope.tenant_id, "s": scope.site_id, "n": limit},
            )
            return sorted(
                (InboxItem(r.id, r.topic, r.resource_id, r.attempts) for r in rows),
                key=lambda item: item.id,
            )

    async def release(self, scope: Scope, item_id: int, error: str, *, give_up: bool) -> None:
        async with scoped(self._engine, scope) as db:
            await db.execute(
                update(webhook_inbox)
                .where(_site(webhook_inbox, scope), webhook_inbox.c.id == item_id)
                .values(status="failed" if give_up else "pending", error=error[:200])
            )


def _site(table: Any, scope: Scope) -> Any:
    return and_(table.c.tenant_id == scope.tenant_id, table.c.site_id == scope.site_id)


def _product_row(p: SyncedProduct) -> dict[str, Any]:
    return {
        "external_id": p.external_id,
        "sku": p.sku,
        "slug": p.slug,
        "name": p.name,
        "kind": p.kind,
        "active": p.active,
        "categories": list(p.categories),
        "brands": list(p.brands),
        "tags": list(p.tags),
        "options": {axis: list(values) for axis, values in p.options.items()},
        "description": p.description,
        "short_description": p.short_description,
        "permalink": p.permalink,
        "image": p.image,
        "price": p.price,
        "regular_price": p.regular_price,
        "stock_status": p.stock_status,
        "stock_quantity": p.stock_quantity,
        "featured": p.featured,
        "rating": p.rating,
        "rating_count": p.rating_count,
        "created": p.created,
        "source_modified": _utc(p.modified),
        "content_hash": content_hash(p),
        "synced_at": func.now(),
    }


def _variant_row(v: SyncedVariant) -> dict[str, Any]:
    return {
        "external_id": v.external_id,
        "sku": v.sku,
        "options": v.options,
        "price": v.price,
        "regular_price": v.regular_price,
        "stock_status": v.stock_status,
        "stock_quantity": v.stock_quantity,
        "active": v.active,
    }


def _variant(r: Any) -> SyncedVariant:
    return SyncedVariant(
        external_id=r.external_id,
        sku=r.sku,
        options=r.options,
        price=float(r.price),
        regular_price=float(r.regular_price),
        stock_status=r.stock_status,
        stock_quantity=r.stock_quantity,
        active=r.active,
    )


def _product(r: Any, variants: list[SyncedVariant]) -> SyncedProduct:
    return SyncedProduct(
        external_id=r.external_id,
        sku=r.sku,
        slug=r.slug,
        name=r.name,
        kind=r.kind,
        active=r.active,
        categories=tuple(r.categories),
        brands=tuple(r.brands),
        tags=tuple(r.tags),
        options={axis: tuple(values) for axis, values in r.options.items()},
        description=r.description,
        short_description=r.short_description,
        permalink=r.permalink,
        image=r.image,
        price=float(r.price),
        regular_price=float(r.regular_price),
        stock_status=r.stock_status,
        stock_quantity=r.stock_quantity,
        featured=r.featured,
        rating=r.rating,
        rating_count=r.rating_count,
        created=r.created,
        modified=_iso(r.source_modified),
        variants=tuple(variants),
    )
