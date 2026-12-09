"""Deletion and retention against real PostgreSQL: what should be gone is gone, and nothing
of another visitor or tenant goes with it."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Postgres, Visitor, needs_postgres, register_tenants
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.adapters.outbound.postgres.preference_store import PostgresPreferenceStore
from vagent.adapters.outbound.postgres.retention import prune_state
from vagent.adapters.outbound.postgres.session_store import PostgresSessionStore
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.application.ports import StateUnavailable, ToolCall
from vagent.config import DatabaseSettings, Settings
from vagent.domain.memory import Preference
from vagent.domain.sessions import Scope, SessionMessage
from vagent.main import create_app

pytestmark = needs_postgres

TABLES = ("visitors", "sessions", "messages", "preferences")


def counts(db: Postgres, where: str = "true") -> dict[str, int]:
    """Rows per table, read as the schema owner (no row-level security)."""
    owner = create_engine(db.owner_url)
    with owner.connect() as conn:
        found: dict[str, int] = {
            t: conn.execute(text(f"SELECT count(*) FROM {t} WHERE {where}")).scalar_one()
            for t in TABLES
        }
    owner.dispose()
    return found


def test_delete_my_data_removes_the_visitor_and_everything_it_owns(
    postgres: Postgres, tmp_path: Path
) -> None:
    remember = ToolCall(
        "c1", "remember_preference", {"key": "brand", "value": "Apple", "quote": "I like Apple"}
    )
    settings = Settings(
        _env_file=None,
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "s" * 32},
        model={"tools": True},
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
    )
    model = FakeTextModel(scripts=[[[remember], "Noted."], ["Hi."], ["Hello."]])
    with TestClient(create_app(settings, model)) as client:
        leaving = Visitor(client, "demo-electronics")
        staying = Visitor(client, "demo-electronics")
        assert leaving.post("/api/v1/turns", json={"message": "I like Apple"}).status_code == 200
        # Streamed turns are the ones kept for a retry, by the widget's own id.
        assert (
            leaving.post(
                "/api/v1/turns/stream",
                json={"message": "and phones", "client_turn_id": "t-leaving"},
            ).status_code
            == 200
        )
        assert (
            staying.post(
                "/api/v1/turns/stream", json={"message": "hello", "client_turn_id": "t-staying"}
            ).status_code
            == 200
        )
        before = counts(postgres)
        deleted = client.delete("/api/v1/widget/visitor", headers=leaving.headers)
        again = client.delete("/api/v1/widget/visitor", headers=leaving.headers)
        refused = leaving.post("/api/v1/turns", json={"message": "still there?"})
        anonymous = client.delete("/api/v1/widget/visitor")
        # Their last reply is gone at once, not when the retry ledger expires.
        gone = client.get("/api/v1/turns/by-client/t-leaving", headers=leaving.headers)
        kept = client.get("/api/v1/turns/by-client/t-staying", headers=staying.headers)
    after = counts(postgres)

    assert before == {"visitors": 2, "sessions": 3, "messages": 6, "preferences": 1}
    assert (deleted.status_code, again.status_code, anonymous.status_code) == (204, 204, 401)
    # Only the other visitor's conversation is left.
    assert after == {"visitors": 1, "sessions": 1, "messages": 2, "preferences": 0}
    assert refused.status_code == 401 and refused.json()["detail"]["code"] == "unknown_visitor"
    assert gone.json()["state"] == "unknown" and kept.json()["state"] == "done"


ACME = ("acme", "acme-shop")
BETA = ("beta", "beta-shop")


def message(content: str) -> SessionMessage:
    return SessionMessage.model_validate(
        {"role": "user", "content": content, "at": datetime.now(UTC)}
    )


def brand(value: str) -> Preference:
    now = datetime.now(UTC)
    return Preference(
        key="brand",
        value=value,
        kind="explicit",
        confidence=1.0,
        updated_at=now,
        expires_at=now + timedelta(days=30),
    )


@asynccontextmanager
async def service_engine(db: Postgres) -> AsyncIterator[AsyncEngine]:
    engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_prune_as_the_service_role_removes_expired_state_of_every_tenant(
    postgres: Postgres,
) -> None:
    register_tenants(postgres, ACME, BETA)
    async with service_engine(postgres) as engine:
        visitors = PostgresVisitorStore(engine)
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=120)
        prefs = PostgresPreferenceStore(engine)
        for tenant, site in (ACME, BETA):
            for label in ("fresh", "stale", "gone"):
                visitor: Scope = await visitors.create(tenant, site)
                session = await store.create(visitor)
                await store.append(session.key, [message(f"{tenant} {label}")])
                await prefs.put(visitor, brand(f"{tenant}-{label}"))
        # Age the rows as time would, as the owner: one visitor's session and preference
        # expired; another visitor unseen for longer than a token lasts.
        owner = create_engine(postgres.owner_url)
        with owner.begin() as conn:
            stale = "SELECT session_id FROM messages WHERE content LIKE '% stale'"
            conn.execute(
                text(
                    f"UPDATE sessions SET expires_at = now() - interval '1 s' WHERE id IN ({stale})"
                )
            )
            conn.execute(
                text(
                    "UPDATE preferences SET expires_at = now() - interval '1 s'"
                    " WHERE value LIKE '%-stale'"
                )
            )
            gone = "SELECT visitor_id FROM preferences WHERE value LIKE '%-gone'"
            conn.execute(
                text(
                    "UPDATE visitors SET last_seen_at = now() - interval '31 days'"
                    f" WHERE id IN ({gone})"
                )
            )
        owner.dispose()

        result = await prune_state(engine, visitor_days=30)
        rerun = await prune_state(engine, visitor_days=30)

    # Per tenant: the stale session (and its message) and preference, and the unseen
    # visitor with its session, message and preference.
    assert (result.sessions, result.preferences, result.visitors) == (2, 2, 2)
    assert result.by_site["acme-shop"] == result.by_site["beta-shop"] == 3
    assert (rerun.sessions, rerun.preferences, rerun.visitors) == (0, 0, 0)
    # The stale visitor itself stays (it was seen); only its expired data went.
    assert counts(postgres) == {"visitors": 4, "sessions": 2, "messages": 2, "preferences": 2}
    owner = create_engine(postgres.owner_url)
    with owner.connect() as conn:
        left: list[str] = list(
            conn.execute(text("SELECT content FROM messages ORDER BY content")).scalars()
        )
    owner.dispose()
    assert left == ["acme fresh", "beta fresh"]


# --- the database cannot answer ------------------------------------------------------------


@pytest.mark.anyio
async def test_an_unreachable_database_is_state_unavailable(tmp_path: Path) -> None:
    # A socket folder with no server in it: the connection fails as during a restart.
    url = f"postgresql+psycopg://vagent@/vagent?host={tmp_path}"
    engine = create_app_engine(DatabaseSettings(url=SecretStr(url), connect_timeout_s=1))
    visitors = PostgresVisitorStore(engine)
    try:
        with pytest.raises(StateUnavailable):
            await visitors.create("demo", "demo-electronics")
    finally:
        await engine.dispose()


def test_a_turn_during_a_database_outage_is_a_retryable_503(
    postgres: Postgres, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        _env_file=None,
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "s" * 32},
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
    )

    async def outage(*_: object, **__: object) -> None:
        raise StateUnavailable("OperationalError")

    with TestClient(create_app(settings, FakeTextModel())) as client:
        visitor = Visitor(client, "demo-electronics")
        monkeypatch.setattr(client.app.state.turn_service, "handle", outage)  # type: ignore[attr-defined]
        plain = visitor.post("/api/v1/turns", json={"message": "hi"})
        streamed = visitor.post("/api/v1/turns/stream", json={"message": "hi"})

    assert plain.status_code == 503 and plain.headers["Retry-After"] == "5"
    assert plain.json()["detail"] == {"code": "state_unavailable"}
    assert '"code":"state_unavailable","retryable":true' in streamed.text.replace(" ", "")
