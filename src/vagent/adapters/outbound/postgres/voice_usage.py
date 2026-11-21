"""PostgreSQL voice usage: one row per visitor, site and UTC day, scoped like every access."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.postgres.schema import visitors, voice_usage
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.domain.sessions import Scope

# Days are UTC days of the database clock, so every process agrees on when a day ends.
_TODAY = func.timezone("UTC", func.now()).cast(voice_usage.c.day.type)


class PostgresVoiceUsage:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def add(self, scope: Scope, seconds: int) -> None:
        if scope.visitor_id is None or seconds <= 0:
            return
        # The visitor may have been deleted during the call: its time still counts for the
        # site, on an unlinked row (visitor_id NULL), as the visitor's earlier rows now are.
        visitor = (
            select(visitors.c.id)
            .where(
                visitors.c.tenant_id == scope.tenant_id,
                visitors.c.site_id == scope.site_id,
                visitors.c.id == uuid.UUID(scope.visitor_id),
            )
            .scalar_subquery()
        )
        statement = insert(voice_usage).values(
            tenant_id=scope.tenant_id,
            site_id=scope.site_id,
            day=_TODAY,
            visitor_id=visitor,
            seconds=seconds,
        )
        # One statement: two connections ending together both count.
        usage = voice_usage.c
        upsert = statement.on_conflict_do_update(
            index_elements=[usage.tenant_id, usage.site_id, usage.day, usage.visitor_id],
            set_={"seconds": usage.seconds + statement.excluded.seconds},
        )
        async with scoped(self._engine, scope) as db:
            await db.execute(upsert)

    async def today(self, scope: Scope) -> tuple[int, int]:
        usage = voice_usage.c
        visitor = uuid.UUID(scope.visitor_id) if scope.visitor_id else None
        query = select(
            func.coalesce(func.sum(usage.seconds).filter(usage.visitor_id == visitor), 0),
            func.coalesce(func.sum(usage.seconds), 0),
        ).where(
            usage.tenant_id == scope.tenant_id, usage.site_id == scope.site_id, usage.day == _TODAY
        )
        async with scoped(self._engine, scope) as db:
            mine, site = (await db.execute(query)).one()
        return int(mine), int(site)
