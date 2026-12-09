"""PostgreSQL session store: application sessions that survive restarts.

Every statement is scoped: the session's id AND its tenant, site and visitor must match, so
a session id alone never reaches another scope's state; and every transaction runs under
row-level security for its tenant and site (scope.py), a second guard independent of the
queries. Each method is one short
transaction (milliseconds); model calls happen between them, never inside one, so a
pooled connection is held only for the statements themselves.

Concurrency without in-process assumptions:
- a read is one statement (the session row with its messages aggregated in order), so it
  sees one consistent snapshot;
- append reserves message positions with one atomic UPDATE of `next_seq` (the row lock it
  takes orders concurrent appends);
- update and set_summary lock the session row (SELECT ... FOR UPDATE / UPDATE) for their
  read-check-write, so a cart confirmation applies once however many requests race;
- a turn's lease is claimed by one conditional UPDATE: of two racing claims, one wins.
"""

import secrets
import uuid
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any, NoReturn

from psycopg.errors import ForeignKeyViolation
from sqlalchemy import ColumnElement, Row, and_, delete, func, insert, select, text, true, update
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from vagent.adapters.outbound.postgres.schema import messages, sessions
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.application.ports import LeaseLost, UnknownSession, UnknownVisitor
from vagent.domain.cart import Cart, CartProposal
from vagent.domain.page import PageState
from vagent.domain.sessions import (
    RecommendationSet,
    Scope,
    Session,
    SessionKey,
    SessionMessage,
    SessionSummary,
)
from vagent.domain.shopping import ShoppingState

_HISTORY = (
    select(
        func.coalesce(
            func.jsonb_agg(
                aggregate_order_by(
                    func.jsonb_build_object(
                        "role", messages.c.role,
                        "content", messages.c.content,
                        "channel", messages.c.channel,
                        "at", messages.c.created_at,
                    ),
                    messages.c.seq,
                )
            ),
            text("'[]'::jsonb"),
        )
    )
    .where(messages.c.session_id == sessions.c.id)
    .scalar_subquery()
    .label("history")
)  # fmt: skip


class PostgresSessionStore:
    def __init__(self, engine: AsyncEngine, *, idle_ttl_s: float, lease_ttl_s: float) -> None:
        self._engine = engine
        self._idle = timedelta(seconds=idle_ttl_s)
        self._lease = timedelta(seconds=lease_ttl_s)

    async def create(self, scope: Scope) -> Session:
        try:
            return await self._create(scope)
        except IntegrityError as error:
            # The token was valid, but its visitor has been deleted since.
            if isinstance(error.orig, ForeignKeyViolation) and scope.visitor_id is not None:
                raise UnknownVisitor(scope.visitor_id) from error
            raise

    async def _create(self, scope: Scope) -> Session:
        async with scoped(self._engine, scope) as db:
            row = (
                await db.execute(
                    insert(sessions)
                    .values(
                        id=secrets.token_urlsafe(16),
                        tenant_id=scope.tenant_id,
                        site_id=scope.site_id,
                        visitor_id=_uuid(scope.visitor_id),
                        expires_at=func.now() + self._idle,
                    )
                    .returning(*sessions.c)
                )
            ).one()
        return _session(row, history=[])

    async def get(self, scope: Scope, session_id: str) -> Session | None:
        async with scoped(self._engine, scope) as db:
            row = (
                await db.execute(select(*sessions.c, _HISTORY).where(_owned(scope, session_id)))
            ).one_or_none()
        return _session(row) if row else None

    async def append(
        self, key: SessionKey, new: Sequence[SessionMessage], *, lease: str | None = None
    ) -> None:
        async with scoped(self._engine, key.scope) as db:
            end = await db.scalar(
                update(sessions)
                .where(_owned(key.scope, key.session_id), _holding(lease))
                .values(next_seq=sessions.c.next_seq + len(new), **self._touch())
                .returning(sessions.c.next_seq)
            )
            if end is None:
                await _refused(db, key)
            start = end - len(new)
            await db.execute(
                insert(messages),
                [
                    {
                        "session_id": key.session_id,
                        "seq": start + i,
                        "tenant_id": key.scope.tenant_id,
                        "site_id": key.scope.site_id,
                        "role": m.role,
                        "channel": m.channel,
                        "content": m.content,
                        "created_at": m.at,
                    }
                    for i, m in enumerate(new)
                ],
            )

    async def set_summary(
        self, key: SessionKey, summary: SessionSummary, folded: int, *, lease: str | None = None
    ) -> None:
        async with scoped(self._engine, key.scope) as db:
            found = await db.scalar(
                update(sessions)
                .where(_owned(key.scope, key.session_id), _holding(lease))
                .values(
                    summary_text=summary.text,
                    summary_covers=summary.covers_messages,
                    summary_source=summary.source,
                    summary_at=summary.at,
                    **self._touch(),
                )
                .returning(sessions.c.id)
            )
            if found is None:
                await _refused(db, key)
            oldest = (
                select(messages.c.seq)
                .where(messages.c.session_id == key.session_id)
                .order_by(messages.c.seq)
                .limit(folded)
            )
            gone = await db.execute(
                delete(messages)
                .where(messages.c.session_id == key.session_id, messages.c.seq.in_(oldest))
                .returning(messages.c.seq)
            )
            if len(gone.all()) != folded:  # the transaction rolls back: nothing changes
                raise ValueError(f"cannot fold {folded} messages: fewer are stored")

    async def set_page(self, key: SessionKey, page: PageState) -> None:
        async with scoped(self._engine, key.scope) as db:
            found = await db.scalar(
                update(sessions)
                .where(_owned(key.scope, key.session_id))
                .values(page=page.model_dump(mode="json"), **self._touch())
                .returning(sessions.c.id)
            )
        if found is None:
            raise UnknownSession(key.session_id)

    async def update(self, key: SessionKey, change: Callable[[Session], Session]) -> Session:
        async with scoped(self._engine, key.scope) as db:
            current = await _locked(db, key)
            session = change(current)
            if (session.messages, session.summary) != (current.messages, current.summary):
                raise ValueError("update cannot change messages or the summary")
            await db.execute(
                update(sessions)
                .where(sessions.c.id == key.session_id)
                .values(
                    page=session.page.model_dump(mode="json") if session.page else None,
                    cart=session.cart.model_dump(mode="json"),
                    proposals=[p.model_dump(mode="json") for p in session.proposals],
                    role=session.role,
                    recommendation=(
                        session.recommendation.model_dump(mode="json")
                        if session.recommendation
                        else None
                    ),
                    shopping=(
                        session.shopping.model_dump(mode="json") if session.shopping else None
                    ),
                    **self._touch(),
                )
            )
        return session

    async def claim_turn(self, key: SessionKey) -> str | None:
        token = secrets.token_urlsafe(12)
        async with scoped(self._engine, key.scope) as db:
            free = sessions.c.lease_until.is_(None) | (sessions.c.lease_until < func.now())
            won = await db.scalar(
                update(sessions)
                .where(_owned(key.scope, key.session_id), free)
                .values(lease_token=token, lease_until=func.now() + self._lease, **self._touch())
                .returning(sessions.c.id)
            )
            if won is not None:
                return token
            exists = await db.scalar(select(sessions.c.id).where(_owned(key.scope, key.session_id)))
        if exists is None:
            raise UnknownSession(key.session_id)
        return None

    async def release_turn(self, key: SessionKey, token: str) -> None:
        async with scoped(self._engine, key.scope) as db:
            await db.execute(
                update(sessions)
                .where(
                    sessions.c.id == key.session_id,
                    sessions.c.tenant_id == key.scope.tenant_id,
                    sessions.c.site_id == key.scope.site_id,
                    sessions.c.lease_token == token,
                )
                .values(lease_token=None, lease_until=None)
            )

    def _touch(self) -> dict[str, Any]:
        """Every write is activity: it moves the idle expiry."""
        return {"updated_at": func.now(), "expires_at": func.now() + self._idle}


def _owned(scope: Scope, session_id: str) -> ColumnElement[bool]:
    """The session with this id in this scope, still live. Every statement starts here."""
    return and_(
        sessions.c.id == session_id,
        sessions.c.tenant_id == scope.tenant_id,
        sessions.c.site_id == scope.site_id,
        sessions.c.visitor_id.is_not_distinct_from(_uuid(scope.visitor_id)),
        sessions.c.expires_at > func.now(),
    )


def _holding(lease: str | None) -> ColumnElement[bool]:
    """A turn's write: only while the session still holds that turn's lease."""
    return sessions.c.lease_token == lease if lease is not None else true()


async def _refused(db: AsyncConnection, key: SessionKey) -> NoReturn:
    """Why a scoped, fenced write matched no row: the lease, or no such session."""
    exists = await db.scalar(select(sessions.c.id).where(_owned(key.scope, key.session_id)))
    if exists is not None:
        raise LeaseLost(key.session_id)
    raise UnknownSession(key.session_id)


async def _locked(db: AsyncConnection, key: SessionKey) -> Session:
    row = (
        await db.execute(
            select(*sessions.c, _HISTORY)
            .where(_owned(key.scope, key.session_id))
            .with_for_update(of=sessions)
        )
    ).one_or_none()
    if row is None:
        raise UnknownSession(key.session_id)
    return _session(row)


def _uuid(value: str | None) -> uuid.UUID | None:
    return uuid.UUID(value) if value is not None else None


def _session(row: Row[Any], history: list[dict[str, Any]] | None = None) -> Session:
    summary = None
    if row.summary_text is not None:
        summary = SessionSummary(
            text=row.summary_text,
            covers_messages=row.summary_covers,
            source=row.summary_source,
            at=row.summary_at,
        )
    return Session(
        session_id=row.id,
        tenant_id=row.tenant_id,
        site_id=row.site_id,
        visitor_id=str(row.visitor_id) if row.visitor_id else None,
        created_at=row.created_at,
        messages=tuple(
            SessionMessage.model_validate(m) for m in (row.history if history is None else history)
        ),
        summary=summary,
        page=PageState.model_validate(row.page) if row.page is not None else None,
        cart=Cart.model_validate(row.cart),
        proposals=tuple(CartProposal.model_validate(p) for p in row.proposals),
        role=row.role,
        recommendation=(
            RecommendationSet.model_validate(row.recommendation) if row.recommendation else None
        ),
        shopping=ShoppingState.model_validate(row.shopping) if row.shopping else None,
    )
