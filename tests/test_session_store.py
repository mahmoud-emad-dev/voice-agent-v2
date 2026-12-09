"""The session store contract, on both stores, and what only real PostgreSQL can prove:
durability across restarts, atomic concurrent writes, turn leases, scoped access."""

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from functools import partial

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Postgres, Visitor, needs_postgres
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.adapters.outbound.postgres.session_store import PostgresSessionStore
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import CartService
from vagent.application.ports import (
    LeaseLost,
    ModelResponse,
    SessionStore,
    TextSink,
    ToolHandler,
    UnknownSession,
)
from vagent.bootstrap import build_turn_service, load_catalogs, load_sites
from vagent.config import DatabaseSettings, Settings
from vagent.domain.page import PageState
from vagent.domain.sessions import (
    RecommendationSet,
    Scope,
    Session,
    SessionMessage,
    SessionSummary,
)
from vagent.domain.shopping import Constraints, ShoppingState
from vagent.domain.turns import Message, TurnRequest
from vagent.main import create_app
from vagent.observability.measurement import TurnRecord

pytestmark = pytest.mark.anyio

SHOP = Scope(tenant_id="demo", site_id="demo-electronics")
PERFUME = Scope(tenant_id="demo", site_id="demo-perfume")
NOW = datetime.now(UTC)
CATALOG = load_catalogs(load_sites())["demo-electronics"]

StoreFactory = Callable[[], AbstractAsyncContextManager[SessionStore]]


def message(role: str, content: str) -> SessionMessage:
    return SessionMessage.model_validate({"role": role, "content": content, "at": NOW})


@asynccontextmanager
async def engine_for(db: Postgres) -> AsyncIterator[AsyncEngine]:
    engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
    try:
        await register_sites(engine, load_sites())
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture(params=["memory", "postgres"])
def store_factory(request: pytest.FixtureRequest) -> StoreFactory:
    @asynccontextmanager
    async def memory() -> AsyncIterator[SessionStore]:
        yield InMemorySessionStore(idle_ttl_s=600, max_sessions=100, lease_ttl_s=60)

    if request.param == "memory":
        return memory
    db: Postgres = request.getfixturevalue("postgres")

    @asynccontextmanager
    async def postgres() -> AsyncIterator[SessionStore]:
        async with engine_for(db) as engine:
            yield PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=60)

    return postgres


# --- the contract, on both stores ------------------------------------------------------


async def test_messages_come_back_in_order_with_the_summary(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        await store.append(session.key, [message("user", "q1"), message("assistant", "a1")])
        await store.append(session.key, [message("user", "q2"), message("assistant", "a2")])
        summary = SessionSummary(text="Wants a phone.", covers_messages=2, source="t", at=NOW)
        await store.set_summary(session.key, summary, folded=2)
        await store.append(session.key, [message("user", "q3")])

        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None
    assert [m.content for m in loaded.messages] == ["q2", "a2", "q3"]
    assert loaded.summary == summary
    assert loaded.created_at == session.created_at


async def test_a_fold_of_more_than_is_stored_changes_nothing(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        await store.append(session.key, [message("user", "q1")])
        summary = SessionSummary(text="x", covers_messages=3, source="t", at=NOW)
        with pytest.raises(ValueError, match="fold"):
            await store.set_summary(session.key, summary, folded=3)
        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None and loaded.summary is None and len(loaded.messages) == 1


async def test_page_state_and_cart_are_session_state(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        page = PageState(view="product", route="/p/NB-PH-001")
        await store.set_page(session.key, page)
        cart = CartService(store)
        offer = await cart.propose(CATALOG, session.key, "NB-PH-001", 1, "256")
        done = await cart.confirm(CATALOG, session.key, offer.proposal_id, "click-0001")
        loaded = await store.get(SHOP, session.session_id)

    assert done.status == "added"
    assert loaded is not None and loaded.page == page
    assert loaded.cart.count == 1 and loaded.proposals[0].confirmed_with == "click-0001"


async def test_the_routed_role_is_kept_with_the_session(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        assert session.role is None
        await store.update(session.key, lambda s: s.model_copy(update={"role": "support"}))
        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None and loaded.role == "support"


async def test_the_recommendation_set_is_kept_with_the_session(store_factory: StoreFactory) -> None:
    made = RecommendationSet(
        set_id="R-t1",
        product_ids=("NB-PH-005", "NB-PH-001"),
        turn_id="t1",
        page_rev=7,
        at_message=2,
    )
    async with store_factory() as store:
        session = await store.create(SHOP)
        assert session.recommendation is None
        await store.update(session.key, lambda s: s.model_copy(update={"recommendation": made}))
        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None and loaded.recommendation == made


async def test_two_open_sessions_never_see_each_others_shopping_state(
    store_factory: StoreFactory,
) -> None:
    async with store_factory() as store:
        mine, other = await store.create(SHOP), await store.create(SHOP)
        for session, topic in ((mine, "phones"), (other, "audio")):
            change = {"shopping": ShoppingState(topic_id=topic)}
            await store.update(session.key, partial(Session.model_copy, update=change))
        topics = [await store.get(SHOP, s.session_id) for s in (mine, other)]
        stranger = await store.get(PERFUME, mine.session_id)

    assert [t.shopping.topic_id for t in topics if t and t.shopping] == ["phones", "audio"]
    assert stranger is None


async def test_a_summary_leaves_the_shopping_state_as_it_was(store_factory: StoreFactory) -> None:
    kept = ShoppingState(revision=1, constraints=Constraints(price_max=3500, brands=("Google",)))
    async with store_factory() as store:
        session = await store.create(SHOP)
        await store.append(
            session.key, [message("user", "a phone up to 3500"), message("assistant", "ok")]
        )
        await store.update(session.key, lambda s: s.model_copy(update={"shopping": kept}))
        summary = SessionSummary(text="Budget 9000.", covers_messages=2, source="m", at=NOW)
        await store.set_summary(session.key, summary, 2)
        loaded = await store.get(SHOP, session.session_id)
        other = await store.get(PERFUME, session.session_id)

    assert loaded is not None and loaded.shopping == kept
    assert other is None


async def test_update_cannot_rewrite_the_conversation(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        with pytest.raises(ValueError, match="cannot change messages or the summary"):
            await store.update(
                session.key, lambda s: s.model_copy(update={"messages": (message("user", "x"),)})
            )


async def test_another_scope_sees_nothing_and_changes_nothing(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        await store.append(session.key, [message("user", "mine")])
        other_site = session.key.model_copy(update={"scope": PERFUME})
        other_visitor = session.key.model_copy(
            update={
                "scope": SHOP.model_copy(
                    update={"visitor_id": "00000000-0000-4000-8000-000000000001"}
                )
            }
        )

        assert await store.get(PERFUME, session.session_id) is None
        assert await store.get(other_visitor.scope, session.session_id) is None
        for key in (other_site, other_visitor):
            with pytest.raises(UnknownSession):
                await store.append(key, [message("user", "theirs")])
            with pytest.raises(UnknownSession):
                await store.update(key, lambda s: s)
            with pytest.raises(UnknownSession):
                await store.claim_turn(key)
        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None and [m.content for m in loaded.messages] == ["mine"]


async def test_one_turn_at_a_time_holds_a_session(store_factory: StoreFactory) -> None:
    async with store_factory() as store:
        session = await store.create(SHOP)
        first = await store.claim_turn(session.key)
        second = await store.claim_turn(session.key)
        assert first is not None and second is None
        await store.release_turn(session.key, "not-the-holder")
        assert await store.claim_turn(session.key) is None
        await store.release_turn(session.key, first)
        assert await store.claim_turn(session.key) is not None


async def test_a_turn_that_lost_its_lease_cannot_write(store_factory: StoreFactory) -> None:
    # A turn ran past its lease and a second turn claimed the session: only the holder writes.
    async with store_factory() as store:
        session = await store.create(SHOP)
        first = await store.claim_turn(session.key)
        assert first is not None
        await store.release_turn(session.key, first)  # as if it had lapsed
        second = await store.claim_turn(session.key)
        assert second is not None
        summary = SessionSummary(text="x", covers_messages=1, source="t", at=NOW)
        with pytest.raises(LeaseLost):
            await store.append(session.key, [message("user", "late")], lease=first)
        with pytest.raises(LeaseLost):
            await store.set_summary(session.key, summary, folded=0, lease=first)
        await store.append(session.key, [message("user", "on time")], lease=second)
        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None and [m.content for m in loaded.messages] == ["on time"]


# --- PostgreSQL only -------------------------------------------------------------------


@needs_postgres
async def test_concurrent_appends_keep_every_message_once_in_order(postgres: Postgres) -> None:
    async with engine_for(postgres) as engine:
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=60)
        session = await store.create(SHOP)
        await asyncio.gather(
            *(
                store.append(session.key, [message("user", f"q{i}"), message("assistant", f"a{i}")])
                for i in range(20)
            )
        )
        loaded = await store.get(SHOP, session.session_id)

    assert loaded is not None and len(loaded.messages) == 40
    contents = [m.content for m in loaded.messages]
    # Each append's pair stays together, whatever order the appends landed in.
    for i in range(0, 40, 2):
        assert contents[i].startswith("q") and contents[i + 1] == "a" + contents[i][1:]


@needs_postgres
async def test_racing_confirmations_add_the_line_once(postgres: Postgres) -> None:
    async with engine_for(postgres) as engine:
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=60)
        cart = CartService(store)
        session = await store.create(SHOP)
        offer = await cart.propose(CATALOG, session.key, "NB-PH-001", 1, "256")
        results = await asyncio.gather(
            *(
                cart.confirm(CATALOG, session.key, offer.proposal_id, f"race-{i:04}")
                for i in range(8)
            )
        )
        loaded = await store.get(SHOP, session.session_id)

    assert sorted(r.status for r in results) == ["added"] + ["already_added"] * 7
    assert loaded is not None and loaded.cart.count == 1


@needs_postgres
async def test_racing_claims_give_the_turn_to_one(postgres: Postgres) -> None:
    async with engine_for(postgres) as engine:
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=60)
        session = await store.create(SHOP)
        claims = await asyncio.gather(*(store.claim_turn(session.key) for _ in range(6)))

    assert sum(c is not None for c in claims) == 1


@needs_postgres
async def test_a_lapsed_lease_or_idle_session_ends_by_itself(postgres: Postgres) -> None:
    owner = create_engine(postgres.owner_url)
    async with engine_for(postgres) as engine:
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=60)
        session = await store.create(SHOP)
        assert await store.claim_turn(session.key) is not None
        # A crashed process never released its lease; its time has run out.
        with owner.begin() as db:
            db.execute(text("UPDATE sessions SET lease_until = now() - interval '1 s'"))
        assert await store.claim_turn(session.key) is not None
        with owner.begin() as db:
            db.execute(text("UPDATE sessions SET expires_at = now() - interval '1 s'"))
        assert await store.get(SHOP, session.session_id) is None
        with pytest.raises(UnknownSession):
            await store.append(session.key, [message("user", "late")])
    owner.dispose()


class StalledModel(FakeTextModel):
    """Answers only when released: the turn is still running when the test acts."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def generate(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: ToolHandler | None = None,
        on_text: TextSink | None = None,
    ) -> ModelResponse:
        self.started.set()
        await asyncio.Event().wait()  # never: the test cancels the turn
        raise AssertionError


@needs_postgres
async def test_a_cancelled_turn_frees_its_session(postgres: Postgres) -> None:
    # The client of a streamed turn went away: the turn is cancelled mid-model-call.
    async with engine_for(postgres) as engine:
        store = PostgresSessionStore(engine, idle_ttl_s=600, lease_ttl_s=60)
        model = StalledModel()
        records: list[TurnRecord] = []
        service = build_turn_service(
            Settings(_env_file=None), model, sessions=store, record=records.append
        )
        session = await store.create(PERFUME)
        turn = asyncio.create_task(
            service.handle(
                TurnRequest(site_id="demo-perfume", session_id=session.session_id, message="hi")
            )
        )
        await model.started.wait()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        assert await store.claim_turn(session.key) is not None


def _settings(db: Postgres, **sessions: object) -> Settings:
    return Settings(
        _env_file=None,
        database={"url": db.sync_url(db.app_url)},
        identity={"token_secret": "s" * 32},
        context={"recent_max_messages": 4},
        sessions={"keep_recent_messages": 2, **sessions},
    )


@needs_postgres
def test_a_conversation_continues_after_a_restart(postgres: Postgres) -> None:
    settings = _settings(postgres)
    before = FakeTextModel()
    with TestClient(create_app(settings, before)) as client:
        visitor = Visitor(client, "demo-perfume")
        first = visitor.post("/api/v1/turns", json={"message": "m1"})
        session_id = first.json()["session_id"]
        for text_ in ("m2", "m3"):
            reply = visitor.post("/api/v1/turns", json={"session_id": session_id, "message": text_})
            assert reply.status_code == 200

    # A new process: nothing carried over in memory. The browser kept its visitor token.
    after = FakeTextModel()
    with TestClient(create_app(settings, after)) as client:
        reply = client.post(
            "/api/v1/turns",
            json={"session_id": session_id, "message": "m4"},
            headers=visitor.headers,
        )
        assert reply.status_code == 200
        assert reply.json()["summary_used"] is True

    # The turn after the restart folded the 6 stored messages into a summary (4 + 2 kept)
    # and was answered from it plus the recent messages, in order.
    _, sent = after.calls[-1]
    assert [m.content for m in sent[:-1]] == ["m3", "[fake] m3"]
    assert sent[-1].content.endswith("m4")
    engine = create_engine(postgres.owner_url)
    with engine.connect() as db:
        rows = db.execute(
            text("SELECT seq, role, content FROM messages WHERE session_id = :id ORDER BY seq"),
            {"id": session_id},
        ).all()
        summary = db.scalar(
            text("SELECT summary_covers FROM sessions WHERE id = :id"), {"id": session_id}
        )
    engine.dispose()
    assert [r.content for r in rows] == ["m3", "[fake] m3", "m4", "[fake] m4"]
    assert [r.seq for r in rows] == [4, 5, 6, 7] and summary == 4


@needs_postgres
def test_a_failed_turn_leaves_the_stored_conversation_as_it_was(postgres: Postgres) -> None:
    settings = _settings(postgres)
    with TestClient(create_app(settings, FakeTextModel())) as client:
        visitor = Visitor(client, "demo-perfume")
        first = visitor.post("/api/v1/turns", json={"message": "m1"})
        session_id = first.json()["session_id"]
    turn = {"session_id": session_id, "message": "lost"}
    with TestClient(create_app(settings, FakeTextModel(fail_with="timeout"))) as client:
        failed = client.post("/api/v1/turns", json=turn, headers=visitor.headers)
        assert failed.status_code == 504
    with TestClient(create_app(settings, FakeTextModel())) as client:
        # The failed turn released the session and stored nothing: the visitor sends again.
        again = client.post("/api/v1/turns", json=turn | {"message": "m2"}, headers=visitor.headers)
        assert again.status_code == 200
    engine = create_engine(postgres.owner_url)
    with engine.connect() as db:
        contents = db.scalars(
            text("SELECT content FROM messages WHERE session_id = :id ORDER BY seq"),
            {"id": session_id},
        ).all()
    engine.dispose()
    assert contents == ["m1", "[fake] m1", "m2", "[fake] m2"]
