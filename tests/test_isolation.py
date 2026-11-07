"""Tenant isolation on real PostgreSQL: the stores' own scoping, and row-level security
underneath it, so a query that forgot its scope still sees nothing of another tenant."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Postgres, needs_postgres
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.adapters.outbound.postgres.preference_store import PostgresPreferenceStore
from vagent.adapters.outbound.postgres.session_store import PostgresSessionStore
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.application.ports import UnknownSession, UnknownVisitor
from vagent.config import DatabaseSettings, Settings
from vagent.domain.memory import Preference
from vagent.domain.sessions import Scope, SessionKey, SessionMessage
from vagent.main import create_app

pytestmark = [pytest.mark.anyio, needs_postgres]

# Two tenants, each with a site; registered by the schema owner, as an operator would.
ACME = ("acme", "acme-shop")
BETA = ("beta", "beta-shop")


def register(db: Postgres) -> None:
    owner = create_engine(db.owner_url)
    with owner.begin() as conn:
        for tenant, site in (ACME, BETA):
            conn.execute(text("INSERT INTO tenants (id) VALUES (:t)"), {"t": tenant})
            conn.execute(
                text("INSERT INTO sites (id, tenant_id) VALUES (:s, :t)"), {"s": site, "t": tenant}
            )
    owner.dispose()


@asynccontextmanager
async def app_engine(db: Postgres) -> AsyncIterator[AsyncEngine]:
    register(db)
    engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
    try:
        yield engine
    finally:
        await engine.dispose()


def message(content: str) -> SessionMessage:
    return SessionMessage.model_validate(
        {"role": "user", "content": content, "at": datetime.now(UTC)}
    )


async def test_one_tenant_cannot_read_or_change_anothers_session(postgres: Postgres) -> None:
    async with app_engine(postgres) as engine:
        visitors = PostgresVisitorStore(engine)
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=120)
        acme = await visitors.create(*ACME)
        beta = await visitors.create(*BETA)
        session = await store.create(acme)
        await store.append(session.key, [message("acme's private words")])
        # Beta's visitor knows the session id and names it from its own scope.
        stolen = SessionKey(scope=beta, session_id=session.session_id)

        assert await store.get(beta, session.session_id) is None
        for attempt in (
            store.append(stolen, [message("injected")]),
            store.claim_turn(stolen),
        ):
            with pytest.raises(UnknownSession):
                await attempt
        # Same tenant and site, another visitor: still not theirs.
        neighbour = await visitors.create(*ACME)
        assert await store.get(neighbour, session.session_id) is None
        kept = await store.get(acme, session.session_id)

    assert kept is not None and [m.content for m in kept.messages] == ["acme's private words"]


async def test_a_session_for_an_unknown_visitor_is_refused(postgres: Postgres) -> None:
    async with app_engine(postgres) as engine:
        visitors = PostgresVisitorStore(engine)
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=120)
        beta = await visitors.create(*BETA)
        # A real visitor id, presented under another tenant's site.
        crossed = Scope(tenant_id=ACME[0], site_id=ACME[1], visitor_id=beta.visitor_id)
        ghost = Scope(tenant_id=ACME[0], site_id=ACME[1], visitor_id=str(uuid.uuid4()))

        for scope in (crossed, ghost):
            with pytest.raises(UnknownVisitor):
                await store.create(scope)
            assert await visitors.touch(scope) is False


def preference(value: str) -> Preference:
    now = datetime.now(UTC)
    return Preference(
        key="brand",
        value=value,
        kind="explicit",
        confidence=1.0,
        updated_at=now,
        expires_at=now + timedelta(days=1),
    )


def as_service(db: Postgres) -> Engine:
    """The service role on a plain connection: SQL with no scoping of its own."""
    return create_engine(db.app_url)


async def test_row_level_security_hides_other_tenants_from_unscoped_sql(
    postgres: Postgres,
) -> None:
    async with app_engine(postgres) as engine:
        visitors = PostgresVisitorStore(engine)
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=120)
        preferences = PostgresPreferenceStore(engine)
        for tenant_site in (ACME, BETA):
            visitor = await visitors.create(*tenant_site)
            session = await store.create(visitor)
            await store.append(session.key, [message(f"{tenant_site[0]} text")])
            await preferences.put(visitor, preference(tenant_site[0]))

    service = as_service(postgres)
    count = "SELECT (SELECT count(*) FROM visitors), (SELECT count(*) FROM sessions),"
    count += " (SELECT count(*) FROM messages), (SELECT count(*) FROM preferences)"
    scope = (
        "SELECT set_config('vagent.tenant_id', :t, true), set_config('vagent.site_id', :s, true)"
    )
    with service.begin() as conn:
        unscoped = tuple(conn.execute(text(count)).one())
    with service.begin() as conn:
        conn.execute(text(scope), {"t": ACME[0], "s": ACME[1]})
        acme_rows = tuple(conn.execute(text(count)).one())
        contents: list[str] = list(conn.execute(text("SELECT content FROM messages")).scalars())
        # An update aimed at the other tenant's rows matches none of them.
        changed = conn.execute(
            text("UPDATE sessions SET summary_text = NULL WHERE tenant_id = :t"), {"t": BETA[0]}
        ).rowcount
    with pytest.raises(DBAPIError, match="row-level security"), service.begin() as conn:
        conn.execute(text(scope), {"t": ACME[0], "s": ACME[1]})
        conn.execute(
            text("INSERT INTO visitors (id, tenant_id, site_id) VALUES (:v, :t, :s)"),
            {"v": uuid.uuid4(), "t": BETA[0], "s": BETA[1]},
        )
    with service.begin() as conn:
        # The scope lives only for its transaction: a pooled connection does not keep it.
        after = tuple(conn.execute(text(count)).one())
    service.dispose()

    assert unscoped == (0, 0, 0, 0)
    assert acme_rows == (1, 1, 1, 1) and contents == ["acme text"]
    assert changed == 0
    assert after == (0, 0, 0, 0)


def test_a_token_for_a_visitor_the_database_does_not_know_is_401(postgres: Postgres) -> None:
    settings = Settings(
        _env_file=None,
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "s" * 32},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        tokens = client.app.state.tokens  # type: ignore[attr-defined]
        ghost = Scope(tenant_id="demo", site_id="demo-perfume", visitor_id=str(uuid.uuid4()))
        token = tokens.issue(ghost).token
        turn = client.post(
            "/api/v1/turns", json={"message": "hi"}, headers={"Authorization": f"Bearer {token}"}
        )
        # The widget then asks again with that token and gets a new visitor.
        renewed = client.post(
            "/api/v1/widget/bootstrap", json={"site_id": "demo-perfume", "token": token}
        )

    assert turn.status_code == 401 and turn.json()["detail"]["code"] == "unknown_visitor"
    assert renewed.status_code == 200
    assert tokens.verify(renewed.json()["token"]).visitor_id != ghost.visitor_id
