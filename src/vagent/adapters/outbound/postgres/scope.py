"""One transaction acting for one scope, under row-level security.

Every query of the stores already names its tenant and site. Row-level security is the
second, independent guard: the policies (migration 0002) show the service role only rows
of the tenant and site set here, for this transaction only (`set_config(..., true)`), so a
pooled connection never carries a scope into the next transaction. A transaction that sets
no scope sees no state rows at all.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vagent.domain.sessions import Scope


@asynccontextmanager
async def scoped(engine: AsyncEngine, scope: Scope) -> AsyncIterator[AsyncConnection]:
    async with engine.begin() as db:
        await db.execute(
            select(
                func.set_config("vagent.tenant_id", scope.tenant_id, True),
                func.set_config("vagent.site_id", scope.site_id, True),
            )
        )
        yield db
