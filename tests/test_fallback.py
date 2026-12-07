"""The approved backup model: when it answers, when it must not, and what the records say."""

from collections.abc import Sequence
from typing import Any

import pytest

from tests.conftest import Postgres
from tests.returns_world import ITEM
from tests.test_delegation import ORDER, Delegating, ask, replies, returning, shop_world
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import (
    ModelError,
    ModelErrorKind,
    ModelResponse,
    TextSink,
    ToolCall,
    ToolHandler,
)
from vagent.application.realtime import InputText, TurnDone
from vagent.application.turn_service import TurnService
from vagent.bootstrap import build_turn_service, load_sites
from vagent.config import Settings
from vagent.domain.turns import Message, TurnRequest
from vagent.observability.measurement import TurnRecord

pytestmark = pytest.mark.anyio

SITE = "demo-electronics"
ASK = TurnRequest(site_id=SITE, message="show me samsung watches")
SEARCH = ToolCall("1", "search_products", {"brand": "samsung", "category": "smartwatches"})
OFFER = ToolCall("2", "propose_add_to_cart", {"product_id": "NB-WT-001", "quantity": 1})


class Failing(FakeTextModel):
    """Runs `calls`, says `said`, then fails."""

    def __init__(
        self,
        kind: ModelErrorKind = "unavailable",
        *,
        calls: Sequence[ToolCall] = (),
        said: str = "",
        status: int | None = None,
    ) -> None:
        super().__init__()
        self._error = ModelError(kind, "down", status=status)
        self._script, self._said = calls, said

    async def generate(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: ToolHandler | None = None,
        on_text: TextSink | None = None,
    ) -> ModelResponse:
        self.calls.append((system, list(messages)))
        if self._script and tools:
            await tools(self._script)
        if self._said and on_text:
            on_text(self._said)
        raise self._error


def service(
    model: FakeTextModel, backup: FakeTextModel | None, records: list[TurnRecord]
) -> TurnService:
    settings = Settings(_env_file=None, model={"tools": True})
    return build_turn_service(
        settings, model, fallback_model=backup, record=records.append, sites=load_sites()
    )


@pytest.mark.parametrize("kind", ["timeout", "rate_limited", "unavailable"])
async def test_the_backup_answers_when_the_provider_fails_and_both_are_recorded(
    kind: ModelErrorKind,
) -> None:
    records: list[TurnRecord] = []
    model, backup = Failing(kind, calls=[SEARCH]), FakeTextModel(scripts=[["from the backup"]])
    turns = service(model, backup, records)
    result = await turns.handle(ASK)
    assert result.reply == "from the backup"
    assert [(r.outcome, r.error_kind, r.fallback_from) for r in records] == [
        ("error", kind, None),
        ("ok", None, kind),
    ]
    assert records[0].turn_id == records[1].turn_id == result.turn_id
    # The next turn does not wait for the failed provider again, and the talk goes on.
    again = await turns.handle(ASK.model_copy(update={"session_id": result.session_id}))
    assert again.recent_messages == 2 and len(model.calls) == 1
    assert records[-1].fallback_from == "resting"


@pytest.mark.parametrize(
    ("model", "why"),
    [
        (Failing(said="We have"), "the visitor has seen part of an answer"),
        (Failing(calls=[OFFER]), "an offer may have been prepared"),
        (Failing("rejected", status=400), "the request itself was refused"),
        (Failing("malformed"), "the model answered, badly"),
    ],
)
async def test_the_turn_fails_where_starting_over_is_not_safe(model: Failing, why: str) -> None:
    backup = FakeTextModel()
    with pytest.raises(ModelError):
        await service(model, backup, []).handle(ASK)
    assert backup.calls == [], why


async def test_a_refused_key_is_the_providers_trouble() -> None:
    result = await service(Failing("rejected", status=401), FakeTextModel(), []).handle(ASK)
    assert result.reply.startswith("[fake]")


async def test_without_a_backup_or_when_it_fails_too_the_turn_fails_once() -> None:
    with pytest.raises(ModelError, match="unavailable"):
        await service(Failing(), None, []).handle(ASK)
    records: list[TurnRecord] = []
    with pytest.raises(ModelError, match="timeout"):
        await service(Failing(), Failing("timeout"), records).handle(ASK)
    assert [r.outcome for r in records] == ["error", "error"]


async def test_a_strong_model_that_is_down_leaves_the_work_to_the_ordinary_one(
    postgres: Postgres,
) -> None:
    async with shop_world(postgres) as run:
        check = ToolCall("c1", "check_return", {**ORDER, "item": ITEM})
        model = FakeTextModel(scripts=[[[check], "المتجر يقبل الإرجاع."]])
        w = await returning(run, model, strong=Failing(), escalation="always")
        _, conn = await w.start()
        conn.emit(InputText("ابغى ارجع السماعة"), ask("returns", "إرجاع السماعة"), TurnDone())
        (reply,) = await replies(conn)
        await w.stop()
    assert reply.content["status"] == "ok"
    record: Any = w.one("delegation")
    assert (record.path, record.model_tier) == ("hybrid_specialist", "cheap")
    assert record.escalation == "forced:strong_unavailable"


async def test_a_doubtful_answer_is_not_asked_again_while_the_stronger_model_is_down(
    postgres: Postgres,
) -> None:
    async with shop_world(postgres) as run:
        doubtful = ["تقدر ترجعها خلال 90 يوم."]  # a number no fact supports
        model = FakeTextModel(scripts=[doubtful, doubtful, doubtful])
        strong = Failing()
        w = await returning(run, model, strong=strong)
        _, conn = await w.start()
        conn.emit(InputText("ابغى ارجع السماعة"), ask("returns", "إرجاع السماعة"), TurnDone())
        await replies(conn)
        assert len(model.calls) == 2  # the strong one failed and the ordinary one stood in
        conn.emit(InputText("ابغى ارجعها اليوم"), ask("returns", "إرجاع", "d2"), TurnDone())
        await replies(conn, 2)
        await w.stop()
    assert len(model.calls) == 3


async def test_with_the_backend_down_a_hybrid_connection_opens_as_direct() -> None:
    w = Delegating(Failing())
    _, conn = await w.start()
    conn.emit(InputText("وريني ساعات"), ask("products", "ساعات"), TurnDone())
    (reply,) = await replies(conn)
    assert reply.content["status"] == "failed"
    await w.stop()
    _, conn = await w.start()  # the visitor calls again
    await w.stop()
    names = {tool.name for tool in conn.setup.tools}
    assert "search_products" in names and "delegate" not in names
    assert w.all("voice_session")[-1].execution_reason == "backend_model_down"


def test_the_session_lease_covers_the_backup_too() -> None:
    real = {"protocol": "openai_chat", "base_url": "https://x.example", "api_key": "k"}
    with pytest.raises(ValueError, match="slowest turn"):
        Settings(_env_file=None, model=real, fallback_model=real)
    Settings(_env_file=None, model=real, fallback_model=real, sessions={"lease_ttl_s": 200})
