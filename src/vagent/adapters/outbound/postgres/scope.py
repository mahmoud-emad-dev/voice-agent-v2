"""One transaction acting for one scope, under row-level security.

Every query of the stores already names its tenant and site. Row-level security is the
second, independent guard: the policies (migration 0002) show the service role only rows
of the tenant and site set here, for this transaction only (`set_config(..., true)`), so a
pooled connection never carries a scope into the next transaction. A transaction that sets
no scope sees no state rows at all.

A database that cannot answer (unreachable, restarting, no free connection within the pool
timeout, a statement over its timeout) is StateUnavailable to the application: a short,
retryable outage, not a bug. Constraint violations and other errors pass through as they are.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vagent.application.ports import StateUnavailable
from vagent.domain.sessions import Scope


@asynccontextmanager
async def scoped(engine: AsyncEngine, scope: Scope) -> AsyncIterator[AsyncConnection]:
    try:
        async with engine.begin() as db:
            await db.execute(
                select(
                    func.set_config("vagent.tenant_id", scope.tenant_id, True),
                    func.set_config("vagent.site_id", scope.site_id, True),
                )
            )
            yield db
    except (OperationalError, InterfaceError, PoolTimeout) as error:
        raise StateUnavailable(type(getattr(error, "orig", None) or error).__name__) from error
