"""PostgreSQL order claims of the guided checkout (application/checkout.py), scoped."""

from datetime import datetime

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.postgres.schema import checkout_orders
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.domain.checkout import PlacedOrder
from vagent.domain.sessions import Scope

_c = checkout_orders.c


class PostgresOrderClaims:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    def _row(self, scope: Scope, cart: str) -> tuple[ColumnElement[bool], ...]:
        return (_c.tenant_id == scope.tenant_id, _c.site_id == scope.site_id, _c.cart == cart)

    async def get(self, scope: Scope, cart: str, key: str) -> PlacedOrder | None:
        query = select(_c.claim).where(*self._row(scope, cart), _c.idempotency_key == key)
        async with scoped(self._engine, scope) as db:
            claim = await db.scalar(query)
        return None if claim is None else PlacedOrder.model_validate(claim)

    async def busy(self, scope: Scope, cart: str, since: datetime) -> bool:
        query = select(_c.idempotency_key).where(
            *self._row(scope, cart), _c.status == "pending", _c.created_at > since
        )
        async with scoped(self._engine, scope) as db:
            return (await db.scalar(query.limit(1))) is not None

    async def put(self, scope: Scope, cart: str, order: PlacedOrder) -> None:
        claim = order.model_dump(mode="json")
        statement = insert(checkout_orders).values(
            tenant_id=scope.tenant_id,
            site_id=scope.site_id,
            cart=cart,
            idempotency_key=order.idempotency_key,
            status=order.status,
            claim=claim,
        )
        upsert = statement.on_conflict_do_update(
            index_elements=[_c.tenant_id, _c.site_id, _c.cart, _c.idempotency_key],
            set_={"status": order.status, "claim": claim},
        )
        async with scoped(self._engine, scope) as db:
            await db.execute(upsert)

    async def drop(self, scope: Scope, cart: str, key: str) -> None:
        async with scoped(self._engine, scope) as db:
            await db.execute(
                delete(checkout_orders).where(*self._row(scope, cart), _c.idempotency_key == key)
            )
