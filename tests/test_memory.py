"""Visitor memory: what counts as stated, what is stored, what reaches the model."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text

from tests.conftest import Postgres, Visitor
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.postgres.database import create_engine as create_app_engine
from vagent.adapters.outbound.postgres.preference_store import PostgresPreferenceStore
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.adapters.outbound.session.memory import (
    InMemoryPreferenceStore,
    InMemorySessionStore,
    InMemoryVisitorStore,
)
from vagent.application.memory import MemoryPolicy, VisitorMemory, render, select, stated_in
from vagent.application.ports import PreferenceStore, ToolCall
from vagent.application.tools.memory import MEMORY_TOOLS
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolContext
from vagent.bootstrap import load_catalogs, load_sites
from vagent.config import DatabaseSettings, Settings
from vagent.domain.memory import Preference, PreferenceKey, PreferenceKind
from vagent.domain.sessions import Scope
from vagent.main import create_app

NOW = datetime.now(UTC)


def pref(
    key: str = "brand",
    value: str = "Apple",
    kind: PreferenceKind = "explicit",
    confidence: float = 1.0,
    age_days: float = 0,
    expires_in_days: float = 30,
) -> Preference:
    at = NOW - timedelta(days=age_days)
    return Preference.model_validate(
        {
            "key": key,
            "value": value,
            "kind": kind,
            "confidence": confidence,
            "session_id": "s" * 22,
            "updated_at": at,
            "expires_at": NOW + timedelta(days=expires_in_days),
        }
    )


# --- policy, without storage ------------------------------------------------------------


@pytest.mark.parametrize(
    ("quote", "message", "stated"),
    [
        ("I prefer Apple", "Honestly  i PREFER apple, show me phones", True),
        ("بحب أبل", "أنا بَحب أبل جداً", True),  # tashkeel does not change the words
        ("I prefer Apple", "show me phones", False),  # the model's words, not the visitor's
        ("ok", "ok show me", False),  # too short to prove anything
    ],
)
def test_a_preference_is_stated_only_when_the_quote_is_in_the_message(
    quote: str, message: str, stated: bool
) -> None:
    assert stated_in(quote, message) is stated


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("key", "value", "quote", "kind"),
    [
        ("brand", "Apple", "I always buy Apple", "explicit"),
        ("budget", "under 3000", "no more than ٣٠٠٠ please", "explicit"),  # by its digits
        # A real quote that does not say the value: the model's inference, not the visitor's.
        ("brand", "Samsung", "I always buy", "inferred"),
        ("brand", "Samsung", "the", "inferred"),
        ("budget", "5000", "no more than ٣٠٠٠ please", "inferred"),
    ],
)
async def test_a_preference_is_explicit_only_when_its_quote_states_the_value(
    key: PreferenceKey, value: str, quote: str, kind: str
) -> None:
    store = InMemoryPreferenceStore()
    scope = await InMemoryVisitorStore().create("demo", "x")
    message = "I always buy Apple, the phones, no more than ٣٠٠٠ please"

    done = await memory(store, scope, message).remember(key, value, quote, 1.0)

    assert done.kind == kind
    assert [p.value for p in await store.current(scope)] == ([value] if kind == "explicit" else [])


def test_only_explicit_or_confident_preferences_reach_the_model_newest_first() -> None:
    policy = MemoryPolicy(min_confidence_to_use=0.8, max_in_context=2)
    stored = [
        pref("brand", "Apple", age_days=3),
        pref("style", "premium", "inferred", 0.6, age_days=0),  # too weak to use
        pref("budget", "under 3000", "inferred", 0.9, age_days=1),
        pref("size", "XL", age_days=5),  # beyond the cap
    ]

    chosen = select(stored, policy)

    assert [p.key for p in chosen] == ["budget", "brand"]
    lines = render(chosen).splitlines()
    assert lines[0].startswith("- budget: under 3000 [inferred, not stated (confidence 0.90")
    assert lines[1].startswith("- brand: Apple [the visitor said so")


def memory(store: PreferenceStore, scope: Scope, message: str, **policy: bool) -> VisitorMemory:
    return VisitorMemory(store, scope, MemoryPolicy(**policy), "s" * 22, message)


@pytest.mark.anyio
async def test_an_inference_is_not_stored_unless_the_policy_allows_it() -> None:
    store, scope = InMemoryPreferenceStore(), await InMemoryVisitorStore().create("demo", "x")
    strict = memory(store, scope, "show me laptops")
    loose = memory(store, scope, "show me laptops", store_inferred=True)

    refused = await strict.remember("style", "premium", "likes premium things", 0.9)
    assert (refused.status, await store.current(scope)) == ("not_stored", [])
    kept = await loose.remember("style", "premium", "likes premium things", 0.9)
    stored = await store.current(scope)

    assert (kept.status, kept.kind) == ("remembered", "inferred")
    assert stored[0].confidence == 0.9 and stored[0].expires_at < NOW + timedelta(days=8)


# --- the store contract, on both stores --------------------------------------------------

StoreFactory = Callable[[], AbstractAsyncContextManager[tuple[PreferenceStore, Scope, Scope]]]


@pytest.fixture(params=["memory", "postgres"])
def stores(request: pytest.FixtureRequest) -> StoreFactory:
    @asynccontextmanager
    async def memory_store() -> AsyncIterator[tuple[PreferenceStore, Scope, Scope]]:
        visitors = InMemoryVisitorStore()
        mine = await visitors.create("demo", "demo-perfume")
        yield InMemoryPreferenceStore(), mine, await visitors.create("demo", "demo-perfume")

    if request.param == "memory":
        return memory_store
    db: Postgres = request.getfixturevalue("postgres")

    @asynccontextmanager
    async def pg_store() -> AsyncIterator[tuple[PreferenceStore, Scope, Scope]]:
        engine = create_app_engine(DatabaseSettings(url=SecretStr(db.sync_url(db.app_url))))
        try:
            await register_sites(engine, load_sites())
            visitors = PostgresVisitorStore(engine)
            mine = await visitors.create("demo", "demo-perfume")
            other = await visitors.create("demo", "demo-perfume")
            yield PostgresPreferenceStore(engine), mine, other
        finally:
            await engine.dispose()

    return pg_store


@pytest.mark.anyio
async def test_store_keeps_one_value_per_key_for_its_visitor_only(stores: StoreFactory) -> None:
    async with stores() as (store, mine, other):
        await store.put(mine, pref("brand", "Apple", age_days=1))
        await store.put(mine, pref("brand", "Samsung"))  # changed their mind
        await store.put(mine, pref("size", "XL", expires_in_days=-1))  # already expired
        await store.put(other, pref("brand", "Nokia"))
        current = await store.current(mine)
        forgotten = await store.forget(mine, "brand")
        again = await store.forget(mine, "brand")
        after = await store.current(mine)
        theirs = await store.current(other)

    assert [(p.key, p.value) for p in current] == [("brand", "Samsung")]
    assert (forgotten, again, after) == (True, False, [])
    assert [p.value for p in theirs] == ["Nokia"]


@pytest.mark.anyio
async def test_an_inference_never_overwrites_what_the_visitor_said(stores: StoreFactory) -> None:
    async with stores() as (store, mine, _):
        await store.put(mine, pref("brand", "Apple"))
        replaced = await store.put(mine, pref("brand", "Samsung", "inferred", 0.95))
        current = await store.current(mine)

    assert replaced is False
    assert [(p.value, p.kind) for p in current] == [("Apple", "explicit")]


# --- end to end over HTTP and PostgreSQL ------------------------------------------------


def test_a_stated_preference_reaches_a_later_conversation_after_a_restart(
    postgres: Postgres, tmp_path: Path
) -> None:
    remember = ToolCall(
        "c1",
        "remember_preference",
        {"key": "brand", "value": "Apple", "quote": "I always buy Apple"},
    )
    settings = Settings(
        _env_file=None,
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "s" * 32},
        model={"tools": True},
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
    )
    first = FakeTextModel(scripts=[[[remember], "Noted."]])
    with TestClient(create_app(settings, first)) as client:
        visitor = Visitor(client, "demo-electronics")
        said = visitor.post("/api/v1/turns", json={"message": "I always buy Apple, any phones?"})
    later = FakeTextModel()
    with TestClient(create_app(settings, later)) as client:
        # A new process and a new conversation; the browser kept its token.
        reply = client.post("/api/v1/turns", json={"message": "hi again"}, headers=visitor.headers)

    assert said.json()["tools"][0]["status"] == "ok"
    recorded = (tmp_path / "t.jsonl").read_text(encoding="utf-8")
    assert '"value":"Apple"' in recorded.replace(" ", "")
    assert "I always buy Apple" not in recorded  # the visitor's own words are not kept
    assert reply.status_code == 200 and reply.json()["session_id"] != said.json()["session_id"]
    system = later.calls[0][0]
    assert "<visitor_preferences>" in system and "- brand: Apple [the visitor said so" in system
    # Stored with its provenance; nothing of the quote is kept.
    owner = create_engine(postgres.owner_url)
    with owner.connect() as db:
        row = db.execute(text("SELECT kind, confidence, session_id, value FROM preferences")).one()
    owner.dispose()
    assert tuple(row) == ("explicit", 1.0, said.json()["session_id"], "Apple")


@pytest.mark.anyio
async def test_memory_tools_are_offered_only_with_a_visitor() -> None:
    # Evaluations run turns in process without a visitor: nothing to remember for.
    session = await InMemorySessionStore(idle_ttl_s=60, max_sessions=4).create(
        Scope(tenant_id="demo", site_id="demo-electronics")
    )
    runner = ToolRunner(SHOP_TOOLS + MEMORY_TOOLS, max_rounds=3)
    store, scope = InMemoryPreferenceStore(), Scope(tenant_id="demo", site_id="x", visitor_id="v")

    def offered(with_memory: bool) -> set[str]:
        ctx = ToolContext(
            site_id="demo-electronics",
            session=session,
            lang="en",
            catalog=load_catalogs(load_sites())[
                "demo-electronics"
            ],  # preferences are shopping ones
            memory=memory(store, scope, "hi") if with_memory else None,
        )
        return {d.name for d in runner.for_turn(ctx, {}).declarations}

    assert "remember_preference" not in offered(False)
    assert {"remember_preference", "forget_preference"} <= offered(True)
