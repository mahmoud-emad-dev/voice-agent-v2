"""PostgreSQL preferences: one row per visitor and key, scoped like every other access."""

import uuid

from sqlalchemy import ColumnElement, Row, and_, delete, func, not_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.postgres.schema import preferences
from vagent.adapters.outbound.postgres.scope import scoped
from vagent.domain.memory import Preference, PreferenceKey
from vagent.domain.sessions import Scope


class PostgresPreferenceStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def current(self, scope: Scope) -> list[Preference]:
        if scope.visitor_id is None:
            return []
        async with scoped(self._engine, scope) as db:
            rows = await db.execute(
                select(preferences)
                .where(_visitor(scope), preferences.c.expires_at > func.now())
                .order_by(preferences.c.updated_at.desc())
            )
            return [_preference(row) for row in rows]

    async def put(self, scope: Scope, preference: Preference) -> bool:
        if scope.visitor_id is None:
            raise ValueError("a preference belongs to a visitor")
        row = {
            "visitor_id": uuid.UUID(scope.visitor_id),
            "tenant_id": scope.tenant_id,
            "site_id": scope.site_id,
            **preference.model_dump(include={"key", "value", "kind", "confidence"}),
            "session_id": preference.session_id,
            "updated_at": preference.updated_at,
            "expires_at": preference.expires_at,
        }
        statement = insert(preferences).values(row)
        held = preferences.c
        new = statement.excluded
        # One statement, so two turns writing the same key cannot interleave: the later
        # write wins, except that an inferred value never replaces a valid explicit one.
        upsert = statement.on_conflict_do_update(
            index_elements=[held.visitor_id, held.key],
            set_={
                "value": new.value,
                "kind": new.kind,
                "confidence": new.confidence,
                "session_id": new.session_id,
                "updated_at": new.updated_at,
                "expires_at": new.expires_at,
            },
            where=not_(
                and_(
                    held.kind == "explicit",
                    new.kind == "inferred",
                    held.expires_at > func.now(),
                )
            ),
        ).returning(held.key)
        async with scoped(self._engine, scope) as db:
            return await db.scalar(upsert) is not None

    async def forget(self, scope: Scope, key: PreferenceKey) -> bool:
        if scope.visitor_id is None:
            return False
        async with scoped(self._engine, scope) as db:
            gone = await db.scalar(
                delete(preferences)
                .where(_visitor(scope), preferences.c.key == key)
                .returning(preferences.c.key)
            )
        return gone is not None


def _visitor(scope: Scope) -> ColumnElement[bool]:
    return and_(
        preferences.c.visitor_id == uuid.UUID(str(scope.visitor_id)),
        preferences.c.tenant_id == scope.tenant_id,
        preferences.c.site_id == scope.site_id,
    )


def _preference(row: Row[tuple[object, ...]]) -> Preference:
    return Preference.model_validate(
        {
            "key": row.key,
            "value": row.value,
            "kind": row.kind,
            "confidence": row.confidence,
            "session_id": row.session_id,
            "updated_at": row.updated_at,
            "expires_at": row.expires_at,
        }
    )
