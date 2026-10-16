import asyncio
import json
from collections.abc import Sequence
from typing import Any

import httpx2
import pytest

from vagent.adapters.outbound.llm.openai_chat import OpenAIChatModel
from vagent.application.ports import ModelError, ToolCall, ToolDeclaration, ToolReply
from vagent.bootstrap import build_model
from vagent.config import ModelSettings
from vagent.domain.turns import Message

MESSAGES = [Message(role="user", content="عندكم عود؟")]


def sse(*chunks: dict[str, Any] | str) -> bytes:
    lines = [f"data: {c if isinstance(c, str) else json.dumps(c)}\n\n" for c in chunks]
    return "".join(lines).encode()


def make_model(handler: Any, timeout_s: float = 5) -> OpenAIChatModel:
    return OpenAIChatModel(
        route="test-route",
        model_id="vendor/model-x",
        base_url="https://llm.example/v1/",
        api_key="test-key",
        temperature=0.3,
        max_output_tokens=200,
        timeout_s=timeout_s,
        reasoning_effort="low",
        transport=httpx2.MockTransport(handler),
    )


@pytest.mark.anyio
async def test_streamed_reply_is_joined_with_usage_and_timing() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        body = sse(
            {"model": "model-x-0925", "choices": [{"delta": {"reasoning": "thinking..."}}]},
            {"choices": [{"delta": {"content": "أيوه، "}}]},
            {"choices": [{"delta": {"content": "عندنا عود."}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 9}},
            "[DONE]",
        )
        return httpx2.Response(200, content=body)

    response = await make_model(handler).generate("system prompt", MESSAGES)

    assert response.text == "أيوه، عندنا عود."
    assert (response.reported_model, response.finish_reason) == ("model-x-0925", "stop")
    assert response.usage is not None and response.usage.output_tokens == 9
    assert response.timing.ttft_ms is not None and response.timing.total_ms > 0
    request = seen[0]
    assert str(request.url) == "https://llm.example/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    sent = json.loads(request.content)
    assert sent["stream"] is True and sent["reasoning_effort"] == "low"
    assert [m["role"] for m in sent["messages"]] == ["system", "user"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (429, b'{"error": {"message": "rate limit"}}', "rate_limited"),
        (401, b'{"error": {"message": "invalid key"}}', "rejected"),
        (503, b"overloaded", "unavailable"),
        (200, sse({"error": {"message": "over capacity", "code": 503}}), "unavailable"),
        (200, sse({"choices": [{"delta": {}, "finish_reason": "length"}]}, "[DONE]"), "malformed"),
        (200, b"data: {not json\n\n", "malformed"),
    ],
)
async def test_provider_failures_become_typed_model_errors(
    status: int, body: bytes, kind: str
) -> None:
    model = make_model(lambda _: httpx2.Response(status, content=body))

    with pytest.raises(ModelError) as error:
        await model.generate("system", MESSAGES)

    assert error.value.kind == kind


@pytest.mark.anyio
async def test_a_slow_stream_times_out_at_the_deadline() -> None:
    async def slow(_: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(1)
        return httpx2.Response(200, content=sse("[DONE]"))

    with pytest.raises(ModelError) as error:
        await make_model(slow, timeout_s=0.05).generate("system", MESSAGES)

    assert error.value.kind == "timeout"


def test_the_model_is_chosen_by_configuration() -> None:
    settings = ModelSettings(
        protocol="openai_chat",
        route="provider-a",
        model_id="openai/gpt-oss-120b",
        base_url="https://llm.example/v1",
        api_key="test-key",
    )

    model = build_model(settings)

    assert isinstance(model, OpenAIChatModel)
    assert (model.info.route, model.info.model_id) == ("provider-a", "openai/gpt-oss-120b")


class StubTools:
    """A ToolHandler that answers every call with a fixed result."""

    def __init__(self, max_rounds: int = 3) -> None:
        self.declarations = [
            ToolDeclaration("get_cart", "The cart.", {"type": "object", "properties": {}})
        ]
        self.seen: list[list[ToolCall]] = []
        self._max = max_rounds

    @property
    def exhausted(self) -> bool:
        return len(self.seen) >= self._max

    async def __call__(self, calls: Sequence[ToolCall]) -> Sequence[ToolReply]:
        self.seen.append(list(calls))
        return [ToolReply(c.id, c.name, {"count": 2}) for c in calls]


@pytest.mark.anyio
@pytest.mark.parametrize("max_rounds", [3, 1])
async def test_tool_calls_are_run_and_the_answer_follows(max_rounds: int) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        usage = {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 10}}
        if len(bodies) == 1:
            call = {"index": 0, "id": "call_a", "function": {"name": "get_cart", "arguments": ""}}
            return httpx2.Response(
                200,
                content=sse(
                    {"choices": [{"delta": {"tool_calls": [call]}}]},
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]
                                }
                            }
                        ]
                    },
                    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                    usage,
                    "[DONE]",
                ),
            )
        text = {"choices": [{"delta": {"content": "Two items."}, "finish_reason": "stop"}]}
        return httpx2.Response(200, content=sse(text, usage, "[DONE]"))

    tools = StubTools(max_rounds)
    streamed: list[str] = []
    response = await make_model(handler).generate(
        "sys", MESSAGES, tools=tools, on_text=streamed.append
    )

    assert response.text == "Two items." and streamed == ["Two items."]
    assert tools.seen == [[ToolCall("call_a", "get_cart", "{}")]]
    assert response.model_calls == 2 and response.usage is not None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (200, 20)
    first, second = bodies
    assert first["tools"][0]["function"]["name"] == "get_cart" and "tool_choice" not in first
    assert second["messages"][-2]["tool_calls"][0]["function"] == {
        "name": "get_cart",
        "arguments": "{}",
    }
    assert second["messages"][-1] == {
        "role": "tool",
        "tool_call_id": "call_a",
        "content": '{"count": 2}',
    }
    assert ("tool_choice" in second) == (max_rounds == 1)
