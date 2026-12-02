"""Return-request workflows as a plain PostgreSQL state machine: one row, short transactions.

A confirmation runs in three steps, none of which holds a transaction across a call to the
shop:

1. claim: under a row lock, a workflow awaiting confirmation (not expired, no live claim)
   gets this click's claim token and `claim_until = now + settle`. A final or pending
   workflow comes back as it is; a live claim means another click is working on it (busy).
2. revalidate against the shop, outside any transaction; still valid -> effect_pending
   (saved before the shop is asked, so a crash from here on is visible). The same write
   checks and renews the claim: a click that lost it while the shop was slow stops here,
   before the effect. A shop that cannot answer leaves the request waiting for a new click.
3. send once, then completed (receipt) or failed (the shop refused). No answer leaves it
   effect_pending for recovery.

Every write after the claim names the claim token, so a click whose claim lapsed cannot
overwrite what recovery did. Recovery takes a lapsed effect_pending claim, asks the shop
whether the return with this workflow's id as reference exists (completed if so), and
otherwise revalidates and sends under the same reference. The settle time must exceed the
shop's effect timeout, or recovery could send while the first request is still in flight.

A final row keeps what was decided, not the proof it was decided with: the order key and
billing email are removed by the write that ends the workflow.
"""

import secrets
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Row, and_, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vagent.adapters.outbound.postgres.schema import workflows
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.application import returns
from vagent.application.returns import ReturnsDesk
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown
from vagent.domain.sessions import Scope
from vagent.domain.workflows import (
    FINAL,
    RejectReason,
    ReturnCase,
    ReturnRequest,
    UnknownWorkflow,
    UserEvent,
    WorkflowState,
    WorkflowStatus,
)

_W = workflows.c


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PostgresReturnWorkflows:
    def __init__(
        self,
        engine: AsyncEngine,
        desks: Mapping[str, ReturnsDesk],
        *,
        ttl: timedelta = timedelta(minutes=15),
        settle: timedelta = timedelta(seconds=90),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._engine = engine
        self._desks = desks
        self._ttl = ttl
        self._settle = settle
        self._clock = clock

    async def check(self, scope: Scope, request: ReturnRequest) -> ReturnCase | RejectReason:
        desk = self._desk(scope)
        return await returns.check(desk.shop, request, desk.window, self._clock())

    async def start(
        self, scope: Scope, session_id: str | None, request: ReturnRequest
    ) -> WorkflowState:
        if scope.visitor_id is None:
            raise ValueError("a return request belongs to a visitor")
        desk = self._desk(scope)
        now = self._clock()
        found = await returns.check(desk.shop, request, desk.window, now)
        status: WorkflowStatus = "rejected" if isinstance(found, str) else "awaiting_confirmation"
        state = WorkflowState(
            workflow_id=str(uuid.uuid4()),
            scope=scope,
            session_id=session_id,
            status=status,
            request=None if status in FINAL else request,
            case=None if isinstance(found, str) else found,
            reason=found if isinstance(found, str) else None,
            history=(status,),
            created_at=now,
            expires_at=now + self._ttl,
        )
        async with scoped(self._engine, scope) as db:
            await db.execute(
                insert(workflows).values(
                    id=uuid.UUID(state.workflow_id),
                    tenant_id=scope.tenant_id,
                    site_id=scope.site_id,
                    visitor_id=uuid.UUID(scope.visitor_id),
                    session_id=session_id,
                    status=status,
                    request=request.model_dump(
                        mode="json", exclude={"proof"} if state.final else None
                    ),
                    return_case=state.case.model_dump(mode="json") if state.case else None,
                    reason=state.reason,
                    history=list(state.history),
                    created_at=now,
                    updated_at=now,
                    expires_at=state.expires_at,
                )
            )
        return state

    async def get(self, scope: Scope, workflow_id: str) -> WorkflowState:
        async with scoped(self._engine, scope) as db:
            row = (await db.execute(select(workflows).where(_this(scope, workflow_id)))).first()
        if row is None:
            raise UnknownWorkflow(workflow_id)
        return _state(row)

    async def resume(self, scope: Scope, workflow_id: str, event: UserEvent) -> WorkflowState:
        now = self._clock()
        token = secrets.token_hex(8)
        async with scoped(self._engine, scope) as db:
            row = await _locked(db, scope, workflow_id)
            state = _state(row)
            if state.final:
                return state
            claimed = row.claim_until is not None and row.claim_until > now
            if state.status == "effect_pending":
                if claimed:
                    return state
                recover = True
            elif claimed:
                return state.model_copy(update={"busy": True})
            elif now >= state.expires_at or event.type == "cancel":
                end: WorkflowStatus = "expired" if now >= state.expires_at else "cancelled"
                ended = await _write(db, scope, workflow_id, None, end, now)
                assert ended is not None  # the row is locked: it is there
                return ended
            else:
                recover = False
                await db.execute(
                    update(workflows)
                    .where(_this(scope, workflow_id))
                    .values(
                        claim_token=token,
                        claim_until=now + self._settle,
                        confirm_key=event.key,
                        updated_at=now,
                    )
                )
        if recover:
            # The click came after an effect was left pending (a crash, a lost answer):
            # finish it the one way recovery does, never by sending again blindly.
            return await self._recover_one(scope, workflow_id) or await self.get(scope, workflow_id)
        return await self._effect(scope, state, token)

    async def recover(self, scope: Scope) -> list[WorkflowState]:
        now = self._clock()
        site = Scope(tenant_id=scope.tenant_id, site_id=scope.site_id)
        async with scoped(self._engine, site) as db:
            ids: list[uuid.UUID] = list(
                await db.scalars(
                    select(_W.id).where(
                        _W.tenant_id == site.tenant_id,
                        _W.site_id == site.site_id,
                        _W.status == "effect_pending",
                        _W.claim_until < now,
                    )
                )
            )
        moved = []
        for workflow_id in ids:
            state = await self._recover_one(site, str(workflow_id))
            if state is not None:
                moved.append(state)
        return moved

    async def _recover_one(self, scope: Scope, workflow_id: str) -> WorkflowState | None:
        now = self._clock()
        token = secrets.token_hex(8)
        async with scoped(self._engine, scope) as db:
            row = (
                await db.execute(
                    update(workflows)
                    .where(
                        _this(scope, workflow_id),
                        _W.status == "effect_pending",
                        _W.claim_until < now,
                    )
                    .values(claim_token=token, claim_until=now + self._settle, updated_at=now)
                    .returning(workflows)
                )
            ).first()
        if row is None:
            return None  # finished meanwhile, or another recovery holds it
        state = _state(row)
        try:
            landed = await self._reconcile(scope, state, token)
        except CommerceError:
            return None  # the shop cannot say yet: the claim lapses, the next pass retries
        return landed or await self._effect(scope, state, token)

    async def _reconcile(
        self, scope: Scope, state: WorkflowState, token: str
    ) -> WorkflowState | None:
        """Completed, if the shop already holds this workflow's return. Raises CommerceError."""
        receipt = await returns.find(self._desk(scope).shop, _open(state), state.workflow_id)
        if receipt is None:
            return None
        return await self._move(
            scope, state.workflow_id, token, "completed", receipt=receipt.model_dump(mode="json")
        )

    async def _effect(self, scope: Scope, state: WorkflowState, token: str) -> WorkflowState:
        """Revalidate, then send once. `state` holds this caller's claim."""
        desk = self._desk(scope)
        recovering = state.status == "effect_pending"
        found = await returns.check(desk.shop, _open(state), desk.window, self._clock())
        if found == "shop_unavailable":
            # No answer is not a refusal. A pending effect waits for the next recovery; a
            # click is given back, so the visitor can press again.
            if not recovering:
                await self._release(scope, state.workflow_id, token)
            current = await self.get(scope, state.workflow_id)
            return current if current.final else current.model_copy(update={"reason": found})
        if found == "already_requested" and recovering:
            # It may be this very return, landed since recovery last asked.
            try:
                landed = await self._reconcile(scope, state, token)
            except CommerceError:
                return await self.get(scope, state.workflow_id)
            if landed is not None:
                return landed
        if isinstance(found, str):
            return await self._move(scope, state.workflow_id, token, "rejected", reason=found)
        if not await self._hold(scope, state, found, token):
            return await self.get(scope, state.workflow_id)
        return await self._send(scope, state, found, token)

    async def _hold(self, scope: Scope, state: WorkflowState, case: ReturnCase, token: str) -> bool:
        """Save effect_pending and renew the claim for the send, in one write that succeeds
        only while this caller still holds the claim. False: someone else took over."""
        now = self._clock()
        values: dict[str, Any] = {
            "return_case": case.model_dump(mode="json"),
            "claim_until": now + self._settle,
            "updated_at": now,
        }
        if state.status != "effect_pending":
            values["status"] = "effect_pending"
            values["history"] = func.array_append(_W.history, "effect_pending")
        async with scoped(self._engine, scope) as db:
            held = await db.execute(
                update(workflows)
                .where(_this(scope, state.workflow_id), _W.claim_token == token)
                .values(**values)
            )
        return held.rowcount == 1

    async def _release(self, scope: Scope, workflow_id: str, token: str) -> None:
        async with scoped(self._engine, scope) as db:
            await db.execute(
                update(workflows)
                .where(_this(scope, workflow_id), _W.claim_token == token)
                .values(claim_token=None, claim_until=None, updated_at=self._clock())
            )

    async def _send(
        self, scope: Scope, state: WorkflowState, case: ReturnCase, token: str
    ) -> WorkflowState:
        shop = self._desk(scope).shop
        try:
            receipt = await returns.send(shop, case, _open(state), state.workflow_id)
        except CommerceError as error:
            return await self._move(scope, state.workflow_id, token, "failed", reason=error.kind)
        except EffectOutcomeUnknown:
            # Maybe recorded, maybe not: stays effect_pending; recovery asks the shop.
            return await self.get(scope, state.workflow_id)
        return await self._move(
            scope, state.workflow_id, token, "completed", receipt=receipt.model_dump(mode="json")
        )

    async def _move(
        self, scope: Scope, workflow_id: str, token: str, status: WorkflowStatus, **values: Any
    ) -> WorkflowState:
        """Write the final status if this caller still holds the claim; otherwise the state as
        whoever took over left it."""
        async with scoped(self._engine, scope) as db:
            moved = await _write(db, scope, workflow_id, token, status, self._clock(), **values)
        return moved if moved is not None else await self.get(scope, workflow_id)

    def _desk(self, scope: Scope) -> ReturnsDesk:
        desk = self._desks.get(scope.site_id)
        if desk is None:
            raise ValueError(f"site {scope.site_id} takes no return requests")
        return desk


async def _locked(db: AsyncConnection, scope: Scope, workflow_id: str) -> Row[Any]:
    row = (
        await db.execute(select(workflows).where(_this(scope, workflow_id)).with_for_update())
    ).first()
    if row is None:
        raise UnknownWorkflow(workflow_id)
    return row


async def _write(
    db: AsyncConnection,
    scope: Scope,
    workflow_id: str,
    token: str | None,
    status: WorkflowStatus,
    now: datetime,
    **values: Any,
) -> WorkflowState | None:
    """End the workflow in `status` (appended to the history), release its claim and drop
    the order proof. `token`: only while that claim holds."""
    guard = [_W.claim_token == token] if token is not None else []
    row = (
        await db.execute(
            update(workflows)
            .where(_this(scope, workflow_id), *guard)
            .values(
                status=status,
                history=func.array_append(_W.history, status),
                request=_W.request.op("-")("proof"),
                claim_token=None,
                claim_until=None,
                updated_at=now,
                **values,
            )
            .returning(workflows)
        )
    ).first()
    return _state(row) if row is not None else None


def _open(state: WorkflowState) -> ReturnRequest:
    assert state.request is not None  # only a final workflow has dropped its request
    return state.request


def _this(scope: Scope, workflow_id: str) -> ColumnElement[bool]:
    try:
        key = uuid.UUID(workflow_id)
    except ValueError as error:
        raise UnknownWorkflow(workflow_id) from error
    conditions = [_W.id == key, _W.tenant_id == scope.tenant_id, _W.site_id == scope.site_id]
    if scope.visitor_id is not None:
        conditions.append(_W.visitor_id == uuid.UUID(scope.visitor_id))
    return and_(*conditions)


def _state(row: Row[Any]) -> WorkflowState:
    return WorkflowState(
        workflow_id=str(row.id),
        scope=Scope(tenant_id=row.tenant_id, site_id=row.site_id, visitor_id=str(row.visitor_id)),
        session_id=row.session_id,
        status=row.status,
        request=None if row.status in FINAL else ReturnRequest.model_validate(row.request),
        case=ReturnCase.model_validate(row.return_case) if row.return_case else None,
        reason=row.reason,
        receipt=row.receipt,
        history=tuple(row.history),
        created_at=row.created_at,
        expires_at=row.expires_at,
    )
