from pathlib import Path

import pytest

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ModelError
from vagent.application.turn_service import (
    HistoryPolicy,
    Pricing,
    Prompt,
    TurnService,
    UnknownSite,
)
from vagent.domain.sites import Site
from vagent.domain.turns import Message, TurnRequest, Usage
from vagent.observability.measurement import TurnRecord

PROMPTS = Path(__file__).parents[1] / "src" / "vagent" / "prompts"
SITE = Site(site_id="demo-perfume", name="Oud & Musk", kind="online perfume shop")


def make_service(
    model: FakeTextModel, records: list[TurnRecord], history: HistoryPolicy | None = None
) -> TurnService:
    return TurnService(
        model,
        sites={SITE.site_id: SITE},
        prompt=Prompt.load(PROMPTS, "base_v1"),
        history=history or HistoryPolicy(max_messages=8, max_chars=6000),
        pricing=Pricing(input_per_m=0.15, output_per_m=0.60),
        record=records.append,
    )


def history(n: int) -> list[Message]:
    roles = ("user", "assistant")
    return [Message(role=roles[i % 2], content=f"message {i}") for i in range(n)]


@pytest.mark.anyio
async def test_a_completed_turn_returns_the_reply_and_writes_one_record() -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    service = make_service(model, records)

    result = await service.handle(
        TurnRequest(site_id="demo-perfume", message="عندكم عود؟", history=history(2))
    )

    assert result.reply == "[fake] عندكم عود؟"
    assert result.prompt_version == "base_v1"
    assert result.model.route == "fake"
    system, sent = model.calls[0]
    assert "Oud & Musk" in system and "$site_name" not in system
    assert [m.content for m in sent] == ["message 0", "message 1", "عندكم عود؟"]

    [record] = records
    assert record.outcome == "ok" and record.turn_id == result.turn_id
    assert (record.history_received, record.history_used) == (2, 2)
    assert record.prompt_sha == Prompt.load(PROMPTS, "base_v1").sha
    assert result.usage is not None and record.input_tokens == result.usage.input_tokens
    assert result.cost_usd is not None and record.cost_usd == result.cost_usd > 0


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        # Last 4 of 9 messages would start with the assistant: that one is dropped too.
        (HistoryPolicy(max_messages=4, max_chars=6000), ["message 6", "message 7", "message 8"]),
        (HistoryPolicy(max_messages=0, max_chars=6000), []),
        (HistoryPolicy(max_messages=8, max_chars=20), ["message 8"]),
    ],
)
@pytest.mark.anyio
async def test_history_is_bounded_and_starts_with_the_user(
    policy: HistoryPolicy, expected: list[str]
) -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    service = make_service(model, records, policy)

    await service.handle(TurnRequest(site_id="demo-perfume", message="hi", history=history(9)))

    _, sent = model.calls[0]
    kept = sent[:-1]
    assert len(kept) <= policy.max_messages
    assert sum(len(m.content) for m in kept) <= policy.max_chars
    assert not kept or kept[0].role == "user"
    assert [m.content for m in kept] == expected
    assert records[0].history_used == len(kept)


@pytest.mark.anyio
async def test_unknown_site_fails_without_calling_the_model() -> None:
    model, records = FakeTextModel(), list[TurnRecord]()

    with pytest.raises(UnknownSite):
        await make_service(model, records).handle(TurnRequest(site_id="nope", message="hi"))

    assert model.calls == [] and records == []


@pytest.mark.anyio
async def test_a_failed_model_call_is_recorded_and_raised() -> None:
    records: list[TurnRecord] = []
    service = make_service(FakeTextModel(fail_with="timeout"), records)

    with pytest.raises(ModelError) as error:
        await service.handle(TurnRequest(site_id="demo-perfume", message="hi"))

    assert error.value.kind == "timeout"
    [record] = records
    assert (record.outcome, record.error_kind) == ("error", "timeout")
    assert record.cost_usd is None and record.turn_ms is not None


def test_cost_uses_reported_tokens_and_the_cached_price() -> None:
    pricing = Pricing(input_per_m=1.0, output_per_m=4.0, cached_input_per_m=0.1)
    usage = Usage(input_tokens=1_000, output_tokens=500, cached_input_tokens=400)

    # 600 uncached x 1.0 + 400 cached x 0.1 + 500 out x 4.0, per million tokens.
    assert pricing.cost_usd(usage) == pytest.approx(0.00264)
