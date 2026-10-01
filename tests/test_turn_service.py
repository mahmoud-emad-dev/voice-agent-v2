from pathlib import Path

import pytest

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.context import ContextBudget
from vagent.application.ports import ModelError
from vagent.application.prompts import PromptRegistry
from vagent.application.turn_service import ContextPolicy, Pricing, TurnService, UnknownSite
from vagent.bootstrap import load_sites
from vagent.domain.turns import Message, TurnRequest, Usage
from vagent.observability.measurement import TurnRecord

PROMPTS = Path(__file__).parents[1] / "src" / "vagent" / "prompts"
PROMPTS_REGISTRY = PromptRegistry(PROMPTS, core="base_v2", site="site_v1")
BUDGET = ContextBudget(
    total=4000, site_profile=250, session_summary=400, recent_turns=1500, page_context=600
)


def make_service(
    model: FakeTextModel, records: list[TurnRecord], context: ContextPolicy | None = None
) -> TurnService:
    return TurnService(
        model,
        sites=load_sites(),
        prompts=PROMPTS_REGISTRY,
        context=context or ContextPolicy("ctx_v1", recent_max_messages=8, budget=BUDGET),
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
    assert result.prompt_version == "base_v2"
    assert result.model.route == "fake"
    system, sent = model.calls[0]
    assert "Oud & Musk" in system and "EGP" in system and "$" not in system
    assert [m.content for m in sent] == ["message 0", "message 1", "عندكم عود؟"]

    [record] = records
    assert record.outcome == "ok" and record.turn_id == result.turn_id
    assert (record.history_received, record.recent_messages) == (2, 2)
    assert record.prompt_sha == PROMPTS_REGISTRY.prompt_sha(None)
    assert record.context_policy.startswith("ctx_v1#")
    # The trace names every section with its source, trust and tokens; never the text.
    assert [(s.name, s.trust, s.included) for s in record.sections] == [
        ("core", "policy", True),
        ("site", "site_config", True),
        ("recent", "conversation", True),
        ("message", "conversation", True),
    ]
    assert record.sections[1].source.startswith("site:demo-perfume|prompt:site_v1#")
    assert record.estimated_input_tokens == sum(s.tokens for s in record.sections)
    assert "عندكم" not in record.model_dump_json()
    assert result.usage is not None and record.input_tokens == result.usage.input_tokens
    assert result.cost_usd is not None and record.cost_usd == result.cost_usd > 0


@pytest.mark.parametrize(
    ("recent_max", "expected"),
    [
        # The last 4 of 9 messages would start with the assistant: that one is dropped too.
        (4, ["message 6", "message 7", "message 8"]),
        (0, []),
    ],
)
@pytest.mark.anyio
async def test_recent_turns_are_bounded_and_start_with_the_user(
    recent_max: int, expected: list[str]
) -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    service = make_service(model, records, ContextPolicy("ctx_v1", recent_max, BUDGET))

    await service.handle(TurnRequest(site_id="demo-perfume", message="hi", history=history(9)))

    _, sent = model.calls[0]
    assert [m.content for m in sent[:-1]] == expected
    assert records[0].recent_messages == len(expected)


@pytest.mark.anyio
async def test_each_site_gets_its_own_profile() -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    service = make_service(model, records)

    await service.handle(TurnRequest(site_id="demo-electronics", message="hi"))

    system, _ = model.calls[0]
    assert "Nabd Electronics" in system and "SAR" in system and "Oud & Musk" not in system
    assert system.startswith(PROMPTS_REGISTRY.core.text.strip())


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
