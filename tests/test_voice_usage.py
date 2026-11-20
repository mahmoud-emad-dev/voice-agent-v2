"""The daily voice limits: seconds per visitor and per site, on both stores, and the ticket
that is refused once either is used up (D-085)."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from tests.conftest import Postgres, Visitor
from tests.fake_voice import FakeVoice
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.adapters.outbound.postgres.voice_usage import PostgresVoiceUsage
from vagent.adapters.outbound.session.memory import InMemoryVisitorStore, InMemoryVoiceUsage
from vagent.application.ports import VoiceUsageStore
from vagent.bootstrap import load_sites
from vagent.config import Settings
from vagent.config.settings import DatabaseSettings
from vagent.domain.sessions import Scope
from vagent.domain.sites import VoiceProfile
from vagent.main import create_app

Stores = Callable[[], AbstractAsyncContextManager[tuple[VoiceUsageStore, Scope, Scope, Scope]]]


@pytest.fixture(params=["memory", "postgres"])
def stores(request: pytest.FixtureRequest) -> Stores:
    @asynccontextmanager
    async def memory() -> AsyncIterator[tuple[VoiceUsageStore, Scope, Scope, Scope]]:
        visitors = InMemoryVisitorStore()
        yield (
            InMemoryVoiceUsage(),
            await visitors.create("demo", "demo-electronics"),
            await visitors.create("demo", "demo-electronics"),
            await visitors.create("demo", "demo-perfume"),
        )

    if request.param == "memory":
        return memory
    db: Postgres = request.getfixturevalue("postgres")

    @asynccontextmanager
    async def postgres() -> AsyncIterator[tuple[VoiceUsageStore, Scope, Scope, Scope]]:
        engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
        try:
            await register_sites(engine, load_sites())
            visitors = PostgresVisitorStore(engine)
            yield (
                PostgresVoiceUsage(engine),
                await visitors.create("demo", "demo-electronics"),
                await visitors.create("demo", "demo-electronics"),
                await visitors.create("demo", "demo-perfume"),
            )
        finally:
            await engine.dispose()

    return postgres


@pytest.mark.anyio
async def test_voice_time_adds_up_per_visitor_and_per_site(stores: Stores) -> None:
    async with stores() as (usage, mine, neighbour, elsewhere):
        await usage.add(mine, 40)
        await usage.add(mine, 20)  # a second connection the same day
        await usage.add(neighbour, 15)
        await usage.add(elsewhere, 500)  # another site: never counted here
        await usage.add(mine, 0)
        counts = await usage.today(mine), await usage.today(neighbour)

    assert counts == ((60, 75), (15, 75))


def test_a_visitor_over_the_daily_voice_time_gets_no_ticket(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
        voice={
            "enabled": True,
            "api_key": "voice-key-0123456789",
            "visitor_daily_s": 60,
            "sites": ["demo-electronics"],
        },
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        client.app.state.voice_port = FakeVoice()  # type: ignore[attr-defined]
        visitor = Visitor(client, "demo-electronics")
        assert visitor.post("/api/v1/voice/tickets", json={}).status_code == 200
        portal = client.portal
        assert portal is not None
        usage: InMemoryVoiceUsage = client.app.state.voice_usage  # type: ignore[attr-defined]
        tokens = client.app.state.tokens  # type: ignore[attr-defined]
        portal.call(usage.add, tokens.verify(visitor.token), 61)
        refused = visitor.post("/api/v1/voice/tickets", json={})
        other = Visitor(client, "demo-electronics").post("/api/v1/voice/tickets", json={})

    assert (refused.status_code, refused.json()["detail"]["code"]) == (429, "voice_daily_cap")
    assert other.status_code == 200  # the site still has time for other visitors


def test_a_cascade_lane_needs_a_language() -> None:
    with pytest.raises(ValidationError, match="language_code"):
        VoiceProfile(lane="cascade")
    with pytest.raises(ValidationError, match="language_code"):
        VoiceProfile(fallback_lane="cascade")
    assert VoiceProfile(lane="cascade", language_code="ar-EG").lane == "cascade"
