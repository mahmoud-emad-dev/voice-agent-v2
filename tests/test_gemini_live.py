"""The Live adapter against a local WebSocket server that speaks the Live message shapes."""

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from tests.test_openai_chat import StubTools
from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.application.ports import ModelError, ToolCall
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


def make_model(url: str, usage_wait: float = 1.0) -> GeminiLiveTextModel:
    return GeminiLiveTextModel(
        route="provider-g",
        model_id="live-a",
        url=url,
        api_key="test-key",
        max_output_tokens=300,
        timeout_s=5,
        usage_wait_s=usage_wait,
    )


@pytest.mark.anyio
async def test_reply_is_the_transcript_with_usage_and_timing() -> None:
    async def handler(session: ServerConnection, *_: Any) -> None:
        await reply(session, "التاني سعره ", "480 جنيه.")

    async with live_server(handler) as (url, seen):
        response = await make_model(url).generate("system prompt", MESSAGES)

        assert response.late_usage is not None
        usage = await response.late_usage

    assert response.text == "التاني سعره 480 جنيه."
    assert response.reported_model == "live-a"
    assert usage is not None
    assert (usage.input_tokens, usage.output_tokens) == (120, 50)
    assert response.timing.ttft_ms is not None and response.timing.connect_ms is not None
    [sent] = seen
    assert sent["key"] == "test-key"
    assert sent["setup"]["model"] == "models/live-a"
    assert sent["setup"]["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert sent["setup"]["systemInstruction"]["parts"][0]["text"] == "system prompt"
    assert [t["role"] for t in sent["content"]["turns"]] == ["user", "model", "user"]
    assert sent["content"]["turnComplete"] is True


@pytest.mark.anyio
@pytest.mark.parametrize("usage_after_s", [0.3, None])
async def test_the_reply_returns_at_generation_complete_not_at_late_usage(
    usage_after_s: float | None,
) -> None:
    """Live sends usage with turnComplete, seconds after the reply: the reply never waits."""

    async def handler(session: ServerConnection, *_: Any) -> None:
        await reply(session, "أهلاً", usage=False)
        if usage_after_s is not None:
            await asyncio.sleep(usage_after_s)
            meta = {"promptTokenCount": 90, "responseTokenCount": 30}
            await session.send(
                json.dumps({"serverContent": {"turnComplete": True}, "usageMetadata": meta})
            )
        await session.wait_closed()

    async with live_server(handler) as (url, _):
        started = time.perf_counter()
        response = await make_model(url, usage_wait=0.6).generate("system", MESSAGES)
        replied_s = time.perf_counter() - started
        assert response.late_usage is not None
        usage = await response.late_usage
        waited_s = time.perf_counter() - started

    assert response.text == "أهلاً" and response.usage is None
    assert replied_s < 0.25
    if usage_after_s is None:
        assert usage is None and waited_s >= 0.6  # bounded by the wait, then given up
    else:
        assert usage is not None and usage.input_tokens == 90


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


@pytest.mark.anyio
@pytest.mark.parametrize("turn_closes_at_call", [False, True])
async def test_tool_calls_are_answered_on_the_same_socket(turn_closes_at_call: bool) -> None:
    """BLOCKING keeps one turn; a turn that closes at the call (non-blocking) still works."""
    responses: list[dict[str, Any]] = []

    async def handler(session: ServerConnection, *_: Any) -> None:
        call = {"id": "fc_1", "name": "get_cart", "args": {}}
        await session.send(json.dumps({"toolCall": {"functionCalls": [call]}}))
        if turn_closes_at_call:
            await session.send(json.dumps({"serverContent": {"turnComplete": True}}))
        responses.append(json.loads(await session.recv())["toolResponse"])
        await reply(session, "Two items.")

    tools = StubTools()
    async with live_server(handler) as (url, seen):
        response = await make_model(url).generate("sys", MESSAGES, tools=tools)

    assert response.text == "Two items." and response.model_calls == 2
    assert tools.seen == [[ToolCall("fc_1", "get_cart", {})]]
    assert responses == [
        {"functionResponses": [{"id": "fc_1", "name": "get_cart", "response": {"count": 2}}]}
    ]
    (declaration,) = seen[0]["setup"]["tools"][0]["functionDeclarations"]
    assert declaration["behavior"] == "BLOCKING"
    assert declaration["parameters"] == {"type": "OBJECT", "properties": {}}


@pytest.mark.anyio
async def test_a_reply_still_arriving_never_times_out_but_a_silent_model_does() -> None:
    """The bound is on silence: a Live model writes at about speaking pace."""

    async def slow(session: ServerConnection, *_: Any) -> None:
        for word in ("one ", "two ", "three "):
            await session.send(
                json.dumps({"serverContent": {"outputTranscription": {"text": word}}})
            )
            await asyncio.sleep(0.4)  # 1.2 s in all, beyond the 0.6 s bound
        await reply(session)

    async def silent(session: ServerConnection, *_: Any) -> None:
        await session.send(json.dumps({"serverContent": {"outputTranscription": {"text": "Hm"}}}))
        await asyncio.sleep(2)

    async with live_server(slow) as (url, _):
        model = make_model(url)
        model._timeout_s = 0.6
        assert (await model.generate("s", MESSAGES)).text == "one two three"
    async with live_server(silent) as (url, _):
        model = make_model(url)
        model._timeout_s = 0.6
        with pytest.raises(ModelError) as stalled:
            await model.generate("s", MESSAGES)
        assert stalled.value.kind == "timeout"


@pytest.mark.anyio
async def test_a_reply_that_never_ends_is_cut_at_the_hard_total() -> None:
    async def endless(session: ServerConnection, *_: Any) -> None:
        while True:
            await session.send(
                json.dumps({"serverContent": {"outputTranscription": {"text": "a "}}})
            )
            await asyncio.sleep(0.1)

    async with live_server(endless) as (url, _):
        model = make_model(url)
        model._max_reply_s = 0.8
        started = time.perf_counter()
        with pytest.raises(ModelError) as cut:
            await model.generate("s", MESSAGES)
        assert cut.value.kind == "timeout" and time.perf_counter() - started < 2


@pytest.mark.anyio
async def test_a_spare_session_saves_the_next_turn_its_setup_and_only_when_it_fits() -> None:
    opened: list[str] = []

    async def session(connection: ServerConnection) -> None:
        setup = json.loads(await connection.recv())["setup"]
        opened.append(setup["systemInstruction"]["parts"][0]["text"])
        await connection.send(json.dumps({"setupComplete": {}}))
        with contextlib.suppress(Exception):
            json.loads(await connection.recv())  # the turn (a spare may never get one)
            await reply(connection, "ok")

    async with serve(session, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        model = GeminiLiveTextModel(
            route="provider-g", model_id="live-a", url=f"ws://127.0.0.1:{port}",
            api_key="k", max_output_tokens=300, timeout_s=5, usage_wait_s=0.2,
            spare_session_s=2,
        )  # fmt: skip
        await model.generate("site A", MESSAGES)
        await asyncio.sleep(0.3)  # the spare is set up in the background
        assert len(opened) == 2  # the turn's session and the spare
        await model.generate("site A", MESSAGES)  # same setup: takes the spare
        assert model.spare_used == 1
        await asyncio.sleep(0.3)
        await model.generate("site B", MESSAGES)  # another prompt: the spare does not fit
        assert model.spare_used == 1
        await model.aclose()
    assert opened[:4] == ["site A", "site A", "site A", "site B"]
