"""Retention of the application state: what has outlived its lifetime is deleted.

- sessions past their idle expiry (their messages go with them);
- preferences past their expiry;
- visitors not seen for longer than a visitor token lasts: their token has expired, so
  they can never come back as that visitor (a returning browser becomes a new one); what
  they still own goes with them;
- catalog sync runs, and webhook deliveries already processed or given up, older than the
  log retention (a delivery still waiting is never deleted);
- voice usage days older than the log retention (only today's count limits voice; a
  deleted visitor's days stay until then, unlinked, so its seconds still count for the site);
- return requests: one nobody answered in time is marked expired and loses its order proof
  (a final row never has one); final ones go at the log retention. One whose effect is
  pending is never touched here: recovery has to learn what the shop did first.

The prune runs as the service role, so row-level security applies: an unscoped DELETE
would see no rows and delete nothing. It goes site by site, each in its own scoped
transaction, over the sites registered in the database (also those no longer configured).
"""

from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.postgres.schema import (
    preferences,
    sessions,
    sites,
    sync_runs,
    visitors,
    voice_usage,
    webhook_inbox,
    workflows,
)
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.domain.sessions import Scope
from vagent.domain.workflows import FINAL


@dataclass
class StatePruned:
    sites: int = 0
    sessions: int = 0
    preferences: int = 0
    visitors: int = 0
    sync_records: int = 0  # sync runs and finished webhook deliveries
    voice_days: int = 0  # voice usage rows (a visitor's or an unlinked day)
    returns: int = 0  # final return requests deleted
    returns_expired: int = 0  # unanswered ones closed
    by_site: dict[str, int] = field(default_factory=dict)  # rows removed per site


async def prune_state(engine: AsyncEngine, *, visitor_days: int, log_days: int = 30) -> StatePruned:
    unseen = func.now() - timedelta(days=visitor_days)
    old = func.now() - timedelta(days=log_days)
    async with engine.connect() as db:
        registered = (await db.execute(select(sites.c.tenant_id, sites.c.id))).all()
    result = StatePruned(sites=len(registered))
    for tenant_id, site_id in registered:
        scope = Scope(tenant_id=tenant_id, site_id=site_id)
        removed = []
        async with scoped(engine, scope) as db:
            closed = await db.execute(
                update(workflows)
                .where(
                    workflows.c.tenant_id == tenant_id,
                    workflows.c.site_id == site_id,
                    workflows.c.status == "awaiting_confirmation",
                    workflows.c.expires_at < func.now(),
                    # Not while a click made in time is still being applied.
                    or_(workflows.c.claim_until.is_(None), workflows.c.claim_until < func.now()),
                )
                .values(
                    status="expired",
                    history=func.array_append(workflows.c.history, "expired"),
                    request=workflows.c.request.op("-")("proof"),
                    claim_token=None,
                    claim_until=None,
                    updated_at=func.now(),
                )
            )
            result.returns_expired += closed.rowcount
            for table, expired in (
                (sessions, sessions.c.expires_at < func.now()),
                (preferences, preferences.c.expires_at < func.now()),
                (visitors, visitors.c.last_seen_at < unseen),
                (sync_runs, sync_runs.c.finished_at < old),
                (
                    webhook_inbox,
                    (webhook_inbox.c.received_at < old)
                    & webhook_inbox.c.status.in_(("done", "failed")),
                ),
                (voice_usage, voice_usage.c.day < func.date(old)),
                (
                    workflows,
                    (workflows.c.updated_at < old) & workflows.c.status.in_(sorted(FINAL)),
                ),
            ):
                # The scope's own predicates too: the policy is the second line, not the first.
                done = await db.execute(
                    delete(table).where(
                        table.c.tenant_id == tenant_id, table.c.site_id == site_id, expired
                    )
                )
                removed.append(done.rowcount)
        result.sessions += removed[0]
        result.preferences += removed[1]
        result.visitors += removed[2]
        result.sync_records += removed[3] + removed[4]
        result.voice_days += removed[5]
        result.returns += removed[6]
        result.by_site[site_id] = sum(removed)
    return result
