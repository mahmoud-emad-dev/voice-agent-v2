"""The shopping state: what a visit is about survives a change of subject, a turn without a
page and a lost connection, and it holds only what the visitor said and the tools verified."""

import asyncio
import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from tests.conftest import (
    ROOT,
    create_database,
    drop_database,
    migrate,
    needs_postgres,
    register_tenants,
)
from tests.test_catalog import service
from tests.test_voice import SITES, World, spoken
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application import voice as voice_module
from vagent.application.cart import CartService
from vagent.application.ports import ModelError, ToolCall
from vagent.application.realtime import InputText, ToolCalls
from vagent.application.shopping import after_turn, named_in, render_shopping
from vagent.application.tools.price_words import price_words
from vagent.application.tools.runner import ToolExecution
from vagent.bootstrap import build_turn_service
from vagent.config import Settings
from vagent.domain.events import ProductsFound, ProductViewed, SearchFilters
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope, Session
from vagent.domain.shopping import Constraints, ShoppingState
from vagent.domain.turns import TurnRequest

SITE = "demo-electronics"
PHONES = ["NB-PH-005", "NB-PH-001"]


def search(status: str = "ok", **args: Any) -> ToolExecution:
    return ToolExecution(
        round=1, call_id="c", name="search_products", status=status, args=args,  # type: ignore[arg-type]
        error=None, ms=1, result_tokens=1, started=0,
    )  # fmt: skip


def turn(
    state: ShoppingState, n: int, words: str, *calls: ToolExecution, shown: list[str] | None = None
) -> ShoppingState:
    return after_turn(
        state, turn_id=f"t{n}", words=words, calls=calls, recommended=shown or [],
        at_message=n * 2, page_rev=None, catalog=service(),
    )  # fmt: skip


def test_going_back_to_a_subject_brings_its_own_limits_and_products() -> None:
    category = service().find(PHONES[0]).category  # type: ignore[union-attr]
    other = next(p for p in service().catalog.products if p.category != category)

    phones = turn(
        ShoppingState(), 1, "أبي جوال تحت ٣٥٠٠", search(category=category, max_price=3500),
        shown=PHONES,
    )  # fmt: skip
    away = turn(
        phones, 2, "under 500", search(category=other.category, max_price=500), shown=[other.id]
    )
    back = turn(away, 3, "back to the phones", search(category=category))

    assert away.topic_id != phones.topic_id and away.constraints.price_max == 500
    assert back.topic_id == phones.topic_id and back.constraints.price_max == 3500
    assert [s.ordered_ids for s in back.recommendation_sets] == [tuple(PHONES), (other.id,)]
    assert (phones.revision, away.revision, back.revision) == (1, 2, 3)


def test_the_first_recommendation_of_a_subject_is_kept_beside_the_latest() -> None:
    """ "Back to the first phone you said" was answered about the one suggested for a mother."""
    category = service().find(PHONES[0]).category  # type: ignore[union-attr]
    ids = [p.id for p in service().catalog.products if p.category == category][:3]
    state = ShoppingState()
    for n, pid in enumerate(ids, 1):
        state = turn(state, n, "a phone", search(category=category), shown=[pid])
    assert [s.ordered_ids for s in state.recommendation_sets] == [(ids[0],), (ids[2],)]
    session = Session(
        session_id="s" * 16, tenant_id="t", site_id=SITE, created_at=datetime.now(UTC),
        shopping=state,
    )  # fmt: skip
    note = render_shopping(session, None, service())
    assert f"your first recommendation here ('back to the first one'): {ids[0]}" in note


def test_details_read_earlier_are_kept_for_later_turns_without_what_can_change() -> None:
    result = {
        "price": 2499, "stock": "low_stock", "specs": {"Weight": "187 g", "Notes": "x" * 600},
        "in_box": ["cable"],
    }  # fmt: skip
    read = ToolExecution(
        round=1, call_id="c", name="get_product", status="ok", args={}, error=None, ms=1,
        result_tokens=1, started=0, result=result,
        events=(ProductViewed(product_id=PHONES[0], product=None),),
    )  # fmt: skip
    state = turn(ShoppingState(), 1, "how heavy is it?", read)
    now = datetime.now(UTC)
    kept = render_shopping(
        Session(
            session_id="s", tenant_id="t", site_id=SITE, created_at=now,
            shopping=state,
        ), None, service(),
    )  # fmt: skip

    # A fact too long for the line is left out whole, never cut.
    assert state.discussed[0].facts == "Weight: 187 g; in the box: cable"
    assert "187 g" in kept and "2499" not in kept and "low_stock" not in kept


def test_a_comparison_leaves_its_facts_with_each_product() -> None:
    compared = ToolExecution(
        round=1, call_id="c", name="compare_products", status="ok", args={}, error=None, ms=1,
        result_tokens=1, started=0,
        result={"product_ids": PHONES, "rows": [
            {"criterion": "weight", "label": "Weight", "values": ["187 g", None]},
            {"criterion": "battery", "label": "Battery", "values": ["4000 mAh", "5000 mAh"]},
        ]},
    )  # fmt: skip
    state = turn(ShoppingState(), 1, "compare them", compared)

    assert {d.product_id: d.facts for d in state.discussed} == {
        PHONES[0]: "Weight: 187 g; Battery: 4000 mAh",
        PHONES[1]: "Battery: 5000 mAh",
    }


def test_only_a_price_the_visitor_said_becomes_their_limit() -> None:
    held = ShoppingState(constraints=Constraints(price_max=2000, brands=("Samsung",)))
    wider = turn(held, 1, "around 5000 is fine", search(max_price=5500, query="iPhone"))
    failed = turn(held, 1, "up to 900", search(status="failed", max_price=900))

    assert wider.constraints.price_max == 2000  # 5500 is the model's number
    assert wider.constraints.brands == ()  # and the search left the old brand out
    assert failed is held


@pytest.mark.anyio
async def test_a_turn_without_a_page_reads_the_state_only_when_it_is_on() -> None:
    async def second_turn(on: bool) -> str:
        find = [ToolCall(id="1", name="search_products", arguments={"brand": "Samsung"})]
        name = service().find("NB-PH-003").name.en  # type: ignore[union-attr]
        model = FakeTextModel(scripts=[[find, f"I suggest the {name}."]])
        settings = Settings(_env_file=None, model={"tools": True}, context={"shopping_state": on})
        turns = build_turn_service(settings, model, record=lambda _: None)
        first = await turns.handle(TurnRequest(site_id=SITE, message="a Samsung phone"))
        await turns.handle(
            TurnRequest(site_id=SITE, message="the first one?", session_id=first.session_id)
        )
        return model.calls[-1][1][-1].content

    kept = await second_turn(on=True)
    assert "<shopping_state>" in kept and "NB-PH-003" in kept
    assert await second_turn(on=False) == "the first one?"


@pytest.mark.anyio
async def test_an_open_checkout_is_told_by_step_and_missing_field_names() -> None:
    session = await InMemorySessionStore(idle_ttl_s=60, max_sessions=1).create(
        Scope(tenant_id="demo", site_id=SITE)
    )
    page = PageState.model_validate(
        {
            "view": "home",
            "route": "/",
            "checkout": {"open": True, "step": "shipping", "missing": ["phone"]},
        }
    )
    assert (
        render_shopping(session, page, None)
        == "checkout on screen, step: shipping; still missing: phone"
    )
    assert render_shopping(session, None, None) == ""


@pytest.mark.anyio
async def test_a_cart_offer_is_told_as_not_added_until_it_is_confirmed_or_too_old() -> None:
    now = [datetime.now(UTC)]
    store = InMemorySessionStore(idle_ttl_s=60, max_sessions=1)
    session = await store.create(Scope(tenant_id="demo", site_id=SITE))
    cart = CartService(store, clock=lambda: now[0])

    async def told() -> str:
        return render_shopping(await store.get(session.key.scope, session.session_id), None, None)  # type: ignore[arg-type]

    offer = await cart.propose(service(), session.key, "NB-PH-001", 2, "256")
    line = await told()
    assert offer.proposal_id in line and "2 x " in line and "Not in the cart" in line
    await cart.confirm(service(), session.key, offer.proposal_id, "click-0001")
    assert await told() == ""
    now[0] -= timedelta(minutes=16)
    await cart.propose(service(), session.key, "NB-PH-001", 1, "256")
    assert await told() == ""


def voice_world(*, on: bool = True) -> World:
    store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
    settings = Settings(_env_file=None, model={"tools": True}, context={"shopping_state": on})
    turns = build_turn_service(
        settings, FakeTextModel(), sessions=store, record=lambda _: None, sites=SITES
    )
    return World(service=turns, store=store)


@pytest.mark.anyio
async def test_a_call_rebuilt_after_a_drop_knows_what_was_recommended_without_a_page() -> None:
    w = voice_world()
    _, first = await w.start()
    call = ToolCall("c1", "search_products", {"brand": "samsung", "category": "smartwatches"})
    first.emit(InputText("وريني ساعات سامسونج"), ToolCalls((call,)))
    await asyncio.wait_for(first.replied.wait(), 5)
    first.emit(*spoken([], ["عندنا ساعة سامسونج."]))
    await w.browser.wait("turn_done")
    first.fail(ModelError("unavailable", "drop"))
    rebuilt = await w.port.connection()
    await w.stop()

    read = rebuilt.setup.history[-1].content
    assert "<shopping_state>" in read and "1. NB-SW-001" in read


@pytest.mark.anyio
@pytest.mark.parametrize("on", [True, False])
async def test_a_spoken_recommendation_is_what_was_said_not_the_search_list(
    on: bool,
) -> None:
    w = voice_world(on=on)
    session, conn = await w.start()
    call = ToolCall("c1", "search_products", {"brand": "samsung", "category": "smartphones"})
    conn.emit(InputText("Samsung phones"), ToolCalls((call,)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    listed = (await w.browser.wait("ui"))["commands"][0]["product_ids"]
    said = [listed[2], listed[0]]
    names = [service().find(i).name.en for i in said]  # type: ignore[union-attr]
    conn.emit(*spoken([], [f"Take the {names[0]} or the {names[1]}."]))
    await w.browser.wait("turn_done")
    await w.stop()

    scope = Scope(tenant_id=SITES[SITE].tenant_id, site_id=SITE)
    stored = await w.store.get(scope, session.session_id or "")
    assert stored is not None and stored.recommendation is not None
    kept = list(stored.recommendation.product_ids)
    assert kept == said if on else kept == listed[: len(kept)]


@pytest.mark.anyio
@pytest.mark.parametrize("on", [True, False])
async def test_a_checkout_step_mid_call_is_told_once_and_only_when_on(
    on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_module, "PAGE_SETTLE_S", 0.05)
    monkeypatch.setattr(voice_module, "PAGE_POLL_S", 0.01)

    def page(rev: int, step: str) -> PageState:
        checkout = {"open": True, "step": step, "missing": []}
        return PageState.model_validate(
            {"view": "home", "route": "/", "rev": rev, "checkout": checkout}
        )

    w = voice_world(on=on)
    session, conn = await w.start(page=page(1, "shipping"))
    await session.page_changed(page(2, "shipping"))  # a repeat is not news
    await session.page_changed(page(3, "payment"))
    await session.page_changed(page(3, "payment"))
    await asyncio.sleep(0.3)
    await w.stop()

    assert len(conn.context) == (1 if on else 0)
    assert not on or "checkout on screen, step: payment" in conn.context[0]
    assert conn.notes == []  # context, not a note: the model is not made to answer


def test_a_product_spoken_its_own_way_is_found_by_its_brand_in_its_place() -> None:
    catalog = service()
    samsung, google = (
        next(p for p in catalog.catalog.products if p.brand == b) for b in ("samsung", "google")
    )
    read = [
        ToolExecution(
            round=1, call_id=p.id, name="get_product", status="ok", args={}, error=None, ms=1,
            result_tokens=1, started=0, events=(ProductViewed(product_id=p.id),),
        )
        for p in (google, samsung)
    ]  # fmt: skip
    said = f"الأول جوال سامسونج جالكسي والثاني {google.name.en}"

    assert named_in(said, read, catalog) == [samsung.id, google.id]
    # Spoken its own way and known by its price, as the page knows it: still the first.
    event = ProductsFound(search=SearchFilters(), product_ids=[google.id, samsung.id], total=2)
    found = replace(read[0], events=(event,))
    priced = f"عندك جهاز ممتاز بسعر {price_words(samsung.price, 'ar')} ريال، أو {google.name.en}"
    assert named_in(priced, [found], catalog) == [samsung.id, google.id]
    # A brand that was not said adds nothing, whatever was looked up.
    assert named_in(f"أنصحك بـ {google.name.en}", read, catalog) == [google.id]


@needs_postgres
def test_rolling_the_migration_back_keeps_the_sessions() -> None:
    name = f"vagent_down_{secrets.token_hex(4)}"
    db = create_database(name)
    try:
        migrate(db)
        register_tenants(db, ("demo", SITE))
        engine = create_engine(db.owner_url)
        with engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO sessions (id, tenant_id, site_id, expires_at, summary_text,"
                    " summary_covers, summary_source, summary_at, shopping) VALUES"
                    " ('session-0123456789', 'demo', :site, now() + interval '1 h', 'kept', 1,"
                    " 'x', now(), '{\"revision\": 1}')"
                ),
                {"site": SITE},
            )
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("VAGENT_DATABASE__URL", db.sync_url(db.owner_url))
            command.downgrade(Config(str(ROOT / "alembic.ini")), "0011")
        with engine.connect() as c:
            assert "shopping" not in {x["name"] for x in inspect(c).get_columns("sessions")}
        migrate(db)
        with engine.connect() as c:
            row = c.execute(text("SELECT summary_text, shopping FROM sessions")).one()
        engine.dispose()
    finally:
        drop_database(name)
    assert tuple(row) == ("kept", None)
