"""The daily voice limits: seconds per visitor and per site, on both stores, and the ticket
that is refused once either is used up (D-085)."""

import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from tests.conftest import Postgres, Visitor
from tests.fake_voice import FakeVoice
from vagent.adapters.inbound.http.voice import Live
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.adapters.outbound.postgres.voice_usage import PostgresVoiceUsage
from vagent.adapters.outbound.session.memory import InMemoryVisitorStore, InMemoryVoiceUsage
from vagent.application.ports import VisitorStore, VoiceUsageStore
from vagent.bootstrap import load_sites
from vagent.config import Settings
from vagent.config.settings import DatabaseSettings
from vagent.domain.sessions import Scope
from vagent.domain.sites import VoiceProfile
from vagent.main import create_app

Stores = Callable[
    [], AbstractAsyncContextManager[tuple[VoiceUsageStore, VisitorStore, Scope, Scope, Scope]]
]


@pytest.fixture(params=["memory", "postgres"])
def stores(request: pytest.FixtureRequest) -> Stores:
    @asynccontextmanager
    async def memory() -> AsyncIterator[tuple[VoiceUsageStore, VisitorStore, Scope, Scope, Scope]]:
        visitors = InMemoryVisitorStore()
        yield (
            InMemoryVoiceUsage(),
            visitors,
            await visitors.create("demo", "demo-electronics"),
            await visitors.create("demo", "demo-electronics"),
            await visitors.create("demo", "demo-perfume"),
        )

    if request.param == "memory":
        return memory
    db: Postgres = request.getfixturevalue("postgres")

    @asynccontextmanager
    async def postgres() -> AsyncIterator[
        tuple[VoiceUsageStore, VisitorStore, Scope, Scope, Scope]
    ]:
        engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
        try:
            await register_sites(engine, load_sites())
            visitors = PostgresVisitorStore(engine)
            yield (
                PostgresVoiceUsage(engine),
                visitors,
                await visitors.create("demo", "demo-electronics"),
                await visitors.create("demo", "demo-electronics"),
                await visitors.create("demo", "demo-perfume"),
            )
        finally:
            await engine.dispose()

    return postgres


@pytest.mark.anyio
async def test_voice_time_adds_up_per_visitor_and_per_site(stores: Stores) -> None:
    async with stores() as (usage, _, mine, neighbour, elsewhere):
        await usage.add(mine, 40)
        await usage.add(mine, 20)  # a second connection the same day
        await usage.add(neighbour, 15)
        await usage.add(elsewhere, 500)  # another site: never counted here
        await usage.add(mine, 0)
        counts = await usage.today(mine), await usage.today(neighbour)

    assert counts == ((60, 75), (15, 75))


@pytest.mark.anyio
async def test_deleting_a_visitor_keeps_its_voice_time_in_the_site_total(stores: Stores) -> None:
    """Otherwise delete-and-bootstrap-again resets the site cap, the only bound on cost."""
    async with stores() as (usage, visitors, mine, neighbour, _):
        await usage.add(mine, 40)
        await usage.add(neighbour, 15)
        assert await visitors.delete(mine)
        await usage.add(mine, 10)  # a call that ends after its visitor was deleted
        site = (await usage.today(neighbour))[1]
        unlinked = (await usage.today(mine))[0]

    assert site == 65
    if isinstance(usage, PostgresVoiceUsage):
        assert unlinked == 0  # the rows no longer name the deleted visitor


def app_settings(tmp_path: Path, database_url: str | None = None, **voice: Any) -> Settings:
    return Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
        voice={
            "enabled": True,
            "api_key": "voice-key-0123456789",
            "sites": ["demo-electronics"],
            **voice,
        },
        database={"url": database_url} if database_url else {},
        identity={"token_secret": "s" * 32},
    )


@pytest.mark.parametrize("ending", ["stop", "drop"])
@pytest.mark.parametrize("store", ["memory", "postgres"])
def test_a_voice_call_counts_its_time_when_it_ends(
    store: str, ending: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both a clean close and an abrupt drop count the call's seconds for the visitor."""
    url = None
    if store == "postgres":
        db: Postgres = request.getfixturevalue("postgres")
        url = db.sync_url(db.app_url)
    with TestClient(create_app(app_settings(tmp_path, url), FakeTextModel())) as client:
        state = client.app.state  # type: ignore[attr-defined]
        state.voice_port = FakeVoice()
        visitor = Visitor(client, "demo-electronics")
        ticket = visitor.post("/api/v1/voice/tickets", json={}).json()["ticket"]
        with client.websocket_connect("/api/v1/voice/ws") as ws:
            ws.send_text(json.dumps({"type": "start", "ticket": ticket}))
            assert json.loads(ws.receive_text())["type"] == "ready"
            time.sleep(1.2)  # whole seconds are counted
            if ending == "stop":
                ws.send_text(json.dumps({"type": "stop"}))
                assert json.loads(ws.receive_text())["type"] == "closed"
            else:
                ws.close()  # the browser is gone without a word
            # Waited for here: leaving the block cancels the handler, which a server does not.
            deadline = time.monotonic() + 5
            while state.voice_sessions and time.monotonic() < deadline:
                time.sleep(0.02)
        portal = client.portal
        assert portal is not None
        counted = portal.call(state.voice_usage.today, state.tokens.verify(visitor.token))

    assert counted == (1, 1)


def test_a_count_that_fails_never_keeps_the_slot(tmp_path: Path) -> None:
    class Failing(InMemoryVoiceUsage):
        async def add(self, scope: Scope, seconds: int) -> None:
            raise RuntimeError("the write failed")

    with TestClient(create_app(app_settings(tmp_path), FakeTextModel())) as client:
        state = client.app.state  # type: ignore[attr-defined]
        state.voice_port = FakeVoice()
        state.voice_usage = Failing()
        visitor = Visitor(client, "demo-electronics")
        ticket = visitor.post("/api/v1/voice/tickets", json={}).json()["ticket"]
        with contextlib.suppress(RuntimeError), client.websocket_connect("/api/v1/voice/ws") as ws:
            ws.send_text(json.dumps({"type": "start", "ticket": ticket}))
            assert json.loads(ws.receive_text())["type"] == "ready"
            ws.send_text(json.dumps({"type": "stop"}))
            ws.receive_text()
        deadline = time.monotonic() + 5
        while state.voice_sessions and time.monotonic() < deadline:
            time.sleep(0.02)
        assert state.voice_sessions == {}


def test_running_calls_count_against_the_daily_voice_time(tmp_path: Path) -> None:
    """Time of calls still running is added at the check, so parallel calls cannot each
    pass it and overrun the cap together."""
    settings = app_settings(tmp_path, visitor_daily_s=60, site_daily_s=120)
    with TestClient(create_app(settings, FakeTextModel())) as client:
        state = client.app.state  # type: ignore[attr-defined]
        state.voice_port = FakeVoice()
        talking, neighbour = (
            Visitor(client, "demo-electronics"),
            Visitor(client, "demo-electronics"),
        )

        def running(visitor: Visitor, seconds: float) -> None:
            scope = state.tokens.verify(visitor.token)
            live = Live(SimpleNamespace(), scope, "ip", time.monotonic() - seconds, in_room=False)  # type: ignore[arg-type]
            state.voice_sessions[f"s-{len(state.voice_sessions)}"] = live

        running(talking, 61)
        mine = talking.post("/api/v1/voice/tickets", json={})
        others = neighbour.post("/api/v1/voice/tickets", json={})
        running(neighbour, 60)  # the site has now used 121 s
        site = Visitor(client, "demo-electronics").post("/api/v1/voice/tickets", json={})
        state.voice_sessions.clear()

    assert (mine.status_code, mine.json()["detail"]["code"]) == (429, "voice_daily_cap")
    assert others.status_code == 200
    assert (site.status_code, site.json()["detail"]["code"]) == (429, "voice_daily_cap")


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
