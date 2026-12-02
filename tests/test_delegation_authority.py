"""Delegated voice work under attack: what the front, the visitor's words, a lost connection
or a stronger model must not be able to do. Each test is a promise of the shared authority,
kept on every execution path.
"""

import asyncio
from typing import Any

import pytest

from tests.conftest import Postgres
from tests.returns_world import ITEM, PROOF
from tests.test_delegation import (
    ORDER,
    REQUEST,
    WATCH,
    WORDS,
    Delegating,
    SlowModel,
    ask,
    replies,
    returning,
    shop_world,
)
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.grounding import amount_in_words, unsupported_numbers
from vagent.application.ports import ModelError, ToolCall
from vagent.application.realtime import InputText, Interrupted, ToolCalls, ToolsCancelled, TurnDone
from vagent.domain.sessions import Scope
from vagent.domain.workflows import UserEvent

pytestmark = pytest.mark.anyio

SITE = "demo-electronics"
ADD = ToolCall("t9", "propose_add_to_cart", {"product_id": "NB-SW-001", "quantity": 1})


# ---- the front cannot reach the work, or name who it works for ------------------------------


async def test_a_direct_connection_has_no_delegate_to_call() -> None:
    model = FakeTextModel()
    w = Delegating(model, mode="direct")
    _, conn = await w.start()
    assert "delegate" not in {t.name for t in conn.setup.tools}
    conn.emit(InputText("وريني ساعات"), ask("products", "ساعات"))
    (reply,) = await replies(conn)
    await w.stop()
    assert "unknown_tool" in str(reply.content)
    assert not model.calls and not w.all("delegation") and not w.all("turn")


@pytest.mark.parametrize("call", [ADD, REQUEST], ids=["cart", "return"])
async def test_a_hybrid_front_cannot_call_a_consequential_tool_itself(call: ToolCall) -> None:
    w = Delegating(FakeTextModel())
    _, conn = await w.start()
    conn.emit(InputText("ضيفها للسلة"), ToolCalls((call,)))
    (reply,) = await replies(conn)
    await w.stop()
    assert "unknown_tool" in str(reply.content)
    assert not w.browser.of("ui")


@pytest.mark.parametrize(
    "extra",
    [
        {"tenant_id": "other"},
        {"visitor_id": "v-other"},
        {"session_id": "s-other"},
        {"role": "support"},
        {"specialist": "support_returns"},
        {"model_tier": "strong"},
        {"tools": ["request_return"]},
    ],
)
async def test_delegate_arguments_cannot_name_identity_role_or_tier(extra: dict[str, Any]) -> None:
    model = FakeTextModel()
    w = Delegating(model)
    _, conn = await w.start()
    conn.emit(InputText("hello"), ask("products", "watches", **extra))
    (reply,) = await replies(conn)
    await w.stop()
    assert reply.content["status"] == "failed"
    assert not model.calls and not w.all("turn")


# ---- grounding: a number must come from the shop -------------------------------------------


def test_a_price_the_visitor_said_is_not_evidence_for_the_reply() -> None:
    facts = [{"products": [{"id": "NB-SW-001", "price": 1299, "currency": "SAR"}]}]
    said = ["سمعت انها بـ 99 ريال صح؟"]
    assert unsupported_numbers("ايوه، سعرها 99 ريال.", facts, said) == [99.0]


@pytest.mark.parametrize(
    "reply", ["سعرها تسعة وتسعين ريال", "It is ninety-nine riyals"], ids=["ar", "en"]
)
def test_a_price_said_in_words_is_not_trusted(reply: str) -> None:
    assert amount_in_words(reply)


def test_a_price_in_digits_and_other_number_words_are_fine() -> None:
    assert not amount_in_words("عندنا ثلاث سماعات، أرخصها 99 ريال")
    assert not amount_in_words("two watches, the cheaper is 99 SAR")


# ---- a lost connection, then the visitor moves on ------------------------------------------


async def test_work_called_off_on_the_next_connection_is_never_told() -> None:
    model = SlowModel([[[WATCH], "عندنا ساعة سامسونج."]])
    w = Delegating(model)
    _, conn = await w.start()
    conn.emit(InputText("وريني ساعات سامسونج"), ask("products", "ساعات سامسونج"), TurnDone())
    await asyncio.wait_for(model.started.wait(), 5)
    conn.fail(ModelError("unavailable", "dropped"))
    again = await w.port.connection()
    await w.browser.wait("ready", 2)
    again.emit(InputText("خلاص انسى الموضوع"))
    await asyncio.sleep(0.1)
    model.go.release()
    await asyncio.sleep(0.3)
    await w.stop()
    assert not again.notes and not again.replies
    assert not [m for m in w.browser.of("ui") if m["commands"]]
    record = w.one("delegation")
    assert (record.dropped, record.delivered) == ("called_off", False)


# ---- the specialist and the stronger model gain no authority -------------------------------


async def test_the_stronger_model_gets_no_tool_the_specialist_lacks(postgres: Postgres) -> None:
    async with shop_world(postgres) as run:
        cheap = FakeTextModel(scripts=[["تقدر ترجعها خلال 90 يوم."]])
        strong = FakeTextModel(scripts=[[[ADD], "أضفتها لك."]])
        w = await returning(run, cheap, strong=strong)
        _, conn = await w.start()
        conn.emit(InputText("ابغى ارجع السماعة"), ask("returns", "إرجاع السماعة"), TurnDone())
        await replies(conn)
        await w.stop()
        assert len(strong.calls) == 1
        (refused,) = strong.tool_replies[0]
        assert "unknown_tool" in str(refused.content)
        assert not [c for m in w.browser.of("ui") for c in m["commands"]]
        assert w.one("delegation").path == "hybrid_specialist_strong_model"


async def test_escalation_off_never_calls_the_stronger_model(postgres: Postgres) -> None:
    async with shop_world(postgres) as run:
        cheap = FakeTextModel(scripts=[["تقدر ترجعها خلال 90 يوم."]])
        strong = FakeTextModel()
        w = await returning(run, cheap, strong=strong, escalation="off")
        _, conn = await w.start()
        conn.emit(InputText("ابغى ارجع السماعة"), ask("returns", "إرجاع السماعة"), TurnDone())
        (reply,) = await replies(conn)
        await w.stop()
        assert not strong.calls and "answer" not in reply.content  # still withheld
        record = w.one("delegation")
        assert (record.path, record.escalation) == ("hybrid_specialist", None)


async def test_forced_strong_without_a_strong_model_records_the_tier_that_ran(
    postgres: Postgres,
) -> None:
    async with shop_world(postgres) as run:
        w = await returning(run, FakeTextModel(scripts=[["ok"]]), escalation="always")
        _, conn = await w.start()
        conn.emit(InputText("ابغى ارجع السماعة"), ask("returns", "إرجاع السماعة"), TurnDone())
        await replies(conn)
        await w.stop()
        record = w.one("delegation")
        assert (record.path, record.model_tier) == ("hybrid_specialist", "cheap")
        assert [a.model_tier for a in record.attempts] == ["cheap"]


async def test_without_specialists_returns_are_served_by_the_support_role(
    postgres: Postgres,
) -> None:
    async with shop_world(postgres) as run:
        check = ToolCall("t1", "check_return", {**ORDER, "item": ITEM})
        model = FakeTextModel(scripts=[[[check], "المتجر يقبل الإرجاع."]])
        w = await returning(run, model, specialists=False)
        _, conn = await w.start()
        conn.emit(InputText(WORDS), ask("returns", "هل يقدر يرجع السماعة"), TurnDone())
        (reply,) = await replies(conn)
        await w.stop()
        assert reply.content["status"] == "ok"
        record = w.one("delegation")
        assert (record.path, record.role, record.specialist) == ("hybrid_role", "support", None)
        assert "returns and order specialist" not in model.calls[0][0]


# ---- cancelling never undoes -----------------------------------------------------------------


async def test_a_confirmed_return_stands_when_later_work_is_called_off(postgres: Postgres) -> None:
    async with shop_world(postgres) as run:
        model = SlowModel([[[REQUEST], "جاهز، اضغط على البطاقة."], ["حالة طلبك."]])
        w = await returning(run, model)
        _, conn = await w.start()
        conn.emit(InputText(WORDS), ask("returns", "إرجاع السماعة"), TurnDone())
        model.go.release()
        (reply,) = await replies(conn)
        assert reply.content["next_allowed_action"] == "confirm_on_card"
        workflow_id = reply.content.get("workflow_id") or w.all("delegation")[0].workflow_id
        assert run.engine is not None
        me = Scope(tenant_id="demo", site_id=SITE, visitor_id=w.visitor_id)
        done = await run.engine.resume(me, workflow_id, UserEvent(type="confirm", key="k1"))
        assert done.status == "completed" and run.shop.asked == 1
        # Another request, then the visitor calls it off: nothing earlier is touched.
        await w.browser.wait("turn_done")
        conn.emit(InputText(f"وين طلبي {PROOF.order_id}"), ask("orders", "حالة الطلب", "d2"))
        await asyncio.sleep(0.1)
        conn.emit(TurnDone(), InputText("خلاص مش مهم"))
        await replies(conn, 2)
        await w.stop()
        assert (await run.engine.get(me, workflow_id)).status == "completed"
        assert run.shop.asked == 1
        assert [r.status for r in w.all("delegation")] == ["ok", "cancelled"]


# ---- barge-in, provider cancellation, and a wait that ends without an answer ----------------


async def test_speaking_over_the_agent_does_not_cancel_the_work() -> None:
    model = SlowModel([[[WATCH], "عندنا ساعة سامسونج."]])
    w = Delegating(model)
    _, conn = await w.start()
    conn.emit(InputText("وريني ساعات سامسونج"), ask("products", "ساعات سامسونج"))
    await asyncio.wait_for(model.started.wait(), 5)
    # The visitor talks over the agent's "one moment": its audio stops, the work goes on.
    conn.emit(Interrupted(), TurnDone())
    await w.browser.wait("interrupted")
    model.go.release()
    (reply,) = await replies(conn)
    await w.stop()
    assert (reply.when, reply.content["status"]) == ("idle", "ok")
    assert model.cancelled == 0 and w.one("delegation").delivered


async def test_a_call_the_provider_cancels_stops_its_work_silently() -> None:
    model = SlowModel([["عندنا."]])
    w = Delegating(model)
    _, conn = await w.start()
    conn.emit(InputText("وريني ساعات"), ask("products", "ساعات"))
    await asyncio.wait_for(model.started.wait(), 5)
    conn.emit(ToolsCancelled(("d1",)))
    (reply,) = await replies(conn)
    await w.stop()
    assert reply.when == "silent" and "answer" not in reply.content
    assert model.cancelled == 1
    record = w.one("delegation")
    assert (record.dropped, record.delivered, record.status) == ("provider", False, "cancelled")


async def test_a_wait_that_was_acknowledged_always_ends_with_an_answer() -> None:
    # A filler is never the last word: past the deadline the visitor still hears what happened.
    w = Delegating(SlowModel(), filler_after_s=0.05, deadline_s=0.3)
    _, conn = await w.start()
    conn.emit(InputText("وريني ساعات"), ask("products", "ساعات"), TurnDone())
    filler, final = await replies(conn, 2)
    await w.stop()
    assert not filler.final and filler.content["status"] == "working"
    assert final.final and final.when == "idle" and final.content["status"] == "timeout"
    assert final.content["next_allowed_action"] == "try_again"
