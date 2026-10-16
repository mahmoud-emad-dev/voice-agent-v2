"""One contract, every real adapter: the promises TurnService relies on, per protocol.

Each protocol gets a fake provider that speaks its wire format (an OpenAI-compatible SSE
stream; a Live WebSocket session). The same scenarios run against both, so a new adapter
proves the contract by joining the matrix. Protocol details stay in each adapter's own
tests.
"""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import httpx2
import pytest
from websockets.asyncio.server import ServerConnection

from tests.test_gemini_live import live_server, reply
from tests.test_openai_chat import sse
from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.adapters.outbound.llm.openai_chat import OpenAIChatModel
from vagent.application.ports import ModelError, TextModelPort
from vagent.domain.turns import Message

SYSTEM = "You are the shop assistant."
MESSAGES = [
    Message(role="user", content="عايز برفان رجالي"),
    Message(role="assistant", content="Sea Musk بـ 480 جنيه."),
    Message(role="user", content="والتاني؟"),
]
# What the fake provider does: answer, refuse for quota, or answer with no text.
Scenario = str
# What the provider received, normalised: system texts and the role sequence.
Seen = Callable[[], list[dict[str, Any]]]


@asynccontextmanager
async def openai_chat(scenario: Scenario) -> AsyncIterator[tuple[TextModelPort, Seen]]:
    received: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        system = [m["content"] for m in body["messages"] if m["role"] == "system"]
        roles = [m["role"] for m in body["messages"] if m["role"] != "system"]
        received.append({"system": system, "roles": roles})
        if scenario == "quota":
            return httpx2.Response(429, json={"error": {"message": "rate limit"}})
        content = "" if scenario == "empty" else "Citrus Breeze بـ 650 جنيه."
        usage = {"prompt_tokens": 90, "completion_tokens": 12}
        return httpx2.Response(
            200,
            content=sse(
                {"choices": [{"delta": {"content": content}, "finish_reason": "stop"}]},
                {"choices": [], "usage": usage},
                "[DONE]",
            ),
        )

    model = OpenAIChatModel(
        route="r",
        model_id="m",
        base_url="https://llm.example/v1",
        api_key="k",
        temperature=0.3,
        max_output_tokens=200,
        timeout_s=5,
        transport=httpx2.MockTransport(handler),
    )
    yield model, lambda: received
    await model.aclose()


@asynccontextmanager
async def gemini_live(scenario: Scenario) -> AsyncIterator[tuple[TextModelPort, Seen]]:
    async def handler(session: ServerConnection, *_: Any) -> None:
        if scenario == "quota":
            await session.close(1011, "You exceeded your current quota")
        elif scenario == "empty":
            await reply(session)
        else:
            await reply(session, "Citrus Breeze ", "بـ 650 جنيه.")

    async with live_server(handler) as (url, raw):
        model = GeminiLiveTextModel(
            route="r", model_id="m", url=url, api_key="k", max_output_tokens=300, timeout_s=5
        )

        def seen() -> list[dict[str, Any]]:
            return [
                {
                    "system": [p["text"] for p in sent["setup"]["systemInstruction"]["parts"]],
                    "roles": [
                        "assistant" if t["role"] == "model" else "user"
                        for t in sent["content"]["turns"]
                    ],
                }
                for sent in raw
            ]

        yield model, seen


ADAPTERS: dict[
    str, Callable[[Scenario], AbstractAsyncContextManager[tuple[TextModelPort, Seen]]]
] = {
    "openai_chat": openai_chat,
    "gemini_live": gemini_live,
}


@pytest.mark.anyio
@pytest.mark.parametrize("protocol", ADAPTERS)
async def test_a_reply_carries_text_usage_and_timing(protocol: str) -> None:
    async with ADAPTERS[protocol]("ok") as (model, seen):
        response = await model.generate(SYSTEM, MESSAGES)
        # Usage comes with the reply, or (Live) after it without holding the reply.
        usage = response.usage or (await response.late_usage if response.late_usage else None)

    assert response.text == "Citrus Breeze بـ 650 جنيه."
    assert usage is not None and usage.input_tokens > 0
    assert response.timing.ttft_ms is not None and response.timing.total_ms > 0
    # System instructions travel apart from the conversation, whose roles keep their order.
    assert seen() == [{"system": [SYSTEM], "roles": ["user", "assistant", "user"]}]
    assert model.info.protocol == protocol


@pytest.mark.anyio
@pytest.mark.parametrize("protocol", ADAPTERS)
@pytest.mark.parametrize(("scenario", "kind"), [("quota", "rate_limited"), ("empty", "malformed")])
async def test_failures_are_typed_and_never_retried(
    protocol: str, scenario: Scenario, kind: str
) -> None:
    async with ADAPTERS[protocol](scenario) as (model, seen):
        with pytest.raises(ModelError) as error:
            await model.generate(SYSTEM, MESSAGES)

    assert error.value.kind == kind
    assert len(seen()) == 1
