"""PostgreSQL visitors: anonymous identities of one site, kept while they keep coming back."""

import uuid

from sqlalchemy import func, insert, update
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.postgres.schema import visitors
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.domain.sessions import Scope


class PostgresVisitorStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(self, tenant_id: str, site_id: str) -> Scope:
        scope = Scope(tenant_id=tenant_id, site_id=site_id, visitor_id=str(uuid.uuid4()))
        async with scoped(self._engine, scope) as db:
            await db.execute(
                insert(visitors).values(
                    id=uuid.UUID(scope.visitor_id), tenant_id=tenant_id, site_id=site_id
                )
            )
        return scope

    async def touch(self, scope: Scope) -> bool:
        if scope.visitor_id is None:
            return False
        async with scoped(self._engine, scope) as db:
            found = await db.scalar(
                update(visitors)
                .where(
                    visitors.c.id == uuid.UUID(scope.visitor_id),
                    visitors.c.tenant_id == scope.tenant_id,
                    visitors.c.site_id == scope.site_id,
                )
                .values(last_seen_at=func.now())
                .returning(visitors.c.id)
            )
        return found is not None
