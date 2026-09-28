"""The Live adapter against a local WebSocket server that speaks the Live message shapes."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.application.ports import ModelError
from vagent.domain.turns import Message

Handler = Callable[[ServerConnection, dict[str, Any], dict[str, Any]], Awaitable[None]]
MESSAGES = [
    Message(role="user", content="عايز برفان رجالي"),
    Message(role="assistant", content="Sea Musk بـ 480 جنيه."),
    Message(role="user", content="سعره كام؟"),
]


async def reply(session: ServerConnection, *chunks: str, usage: bool = True) -> None:
    for chunk in chunks:
        await session.send(json.dumps({"serverContent": {"outputTranscription": {"text": chunk}}}))
    await session.send(json.dumps({"serverContent": {"generationComplete": True}}))
    if usage:
        meta = {"promptTokenCount": 120, "responseTokenCount": 40, "thoughtsTokenCount": 10}
        await session.send(
            json.dumps({"serverContent": {"turnComplete": True}, "usageMetadata": meta})
        )


@asynccontextmanager
async def live_server(handler: Handler) -> AsyncIterator[tuple[str, list[dict[str, Any]]]]:
    """Run `handler(session, setup, client_content)` per session; collect what clients sent."""
    seen: list[dict[str, Any]] = []

    async def session(connection: ServerConnection) -> None:
        setup = json.loads(await connection.recv())["setup"]
        await connection.send(json.dumps({"setupComplete": {}}))
        content = json.loads(await connection.recv())["clientContent"]
        headers = connection.request.headers if connection.request else {}
        seen.append({"setup": setup, "content": content, "key": headers.get("x-goog-api-key")})
        await handler(connection, setup, content)

    async with serve(session, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}", seen


def make_model(url: str, grace: float = 1.0) -> GeminiLiveTextModel:
    return GeminiLiveTextModel(
        route="provider-g",
        model_id="live-a",
        url=url,
        api_key="test-key",
        max_output_tokens=300,
        timeout_s=5,
        usage_grace_s=grace,
    )


@pytest.mark.anyio
async def test_reply_is_the_transcript_with_usage_and_timing() -> None:
    async def handler(session: ServerConnection, *_: Any) -> None:
        await reply(session, "التاني سعره ", "480 جنيه.")

    async with live_server(handler) as (url, seen):
        response = await make_model(url).generate("system prompt", MESSAGES)

    assert response.text == "التاني سعره 480 جنيه."
    assert response.reported_model == "live-a"
    assert response.usage is not None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (120, 50)
    assert response.timing.ttft_ms is not None and response.timing.connect_ms is not None
    [sent] = seen
    assert sent["key"] == "test-key"
    assert sent["setup"]["model"] == "models/live-a"
    assert sent["setup"]["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert sent["setup"]["systemInstruction"]["parts"][0]["text"] == "system prompt"
    assert [t["role"] for t in sent["content"]["turns"]] == ["user", "model", "user"]
    assert sent["content"]["turnComplete"] is True


@pytest.mark.anyio
async def test_a_reply_without_usage_returns_after_the_grace_period() -> None:
    async def handler(session: ServerConnection, *_: Any) -> None:
        await reply(session, "أهلاً", usage=False)
        await session.wait_closed()

    async with live_server(handler) as (url, _):
        response = await make_model(url, grace=0.1).generate("system", MESSAGES)

    assert response.text == "أهلاً" and response.usage is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("code", "reason", "kind"),
    [
        (1007, "response modality not supported", "rejected"),
        (1011, "You exceeded your current quota", "rate_limited"),
        (1011, "internal error", "unavailable"),
    ],
)
async def test_close_codes_become_typed_errors_without_a_retry(
    code: int, reason: str, kind: str
) -> None:
    async def handler(session: ServerConnection, *_: Any) -> None:
        await session.close(code, reason)

    async with live_server(handler) as (url, seen):
        with pytest.raises(ModelError) as error:
            await make_model(url).generate("system", MESSAGES)

    assert error.value.kind == kind
    assert len(seen) == 1  # no hidden retry
