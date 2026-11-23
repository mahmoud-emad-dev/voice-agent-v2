"""Deepgram streaming STT: the query it opens, how its messages become utterances, the
stream against a local server speaking its messages, and when the app builds it. The
provider itself is measured by the STT microbench, not here."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi.testclient import TestClient
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.speech.deepgram import DeepgramStt, Utterances
from vagent.application.ports import ModelError
from vagent.application.speech import Final, Partial, SttConfig
from vagent.config import Settings
from vagent.main import create_app


def results(
    text: str, start: float, duration: float, *, final: bool, speech_final: bool = False
) -> dict[str, Any]:
    return {
        "type": "Results",
        "start": start,
        "duration": duration,
        "is_final": final,
        "speech_final": speech_final,
        "channel": {"alternatives": [{"transcript": text, "confidence": 0.9}]},
    }


def test_the_stream_asks_for_the_pinned_language_pcm_and_each_keyterm() -> None:
    stt = DeepgramStt(api_key="secret-key-value")
    url = stt.query(SttConfig(language="ar-EG", keyterms=("Pixel 8 Pro", "سامسونج")))
    query = parse_qsl(urlsplit(url).query)
    assert ("model", "nova-3") in query and ("language", "ar-EG") in query
    assert ("encoding", "linear16") in query and ("sample_rate", "16000") in query
    assert [v for k, v in query if k == "keyterm"] == ["Pixel 8 Pro", "سامسونج"]
    assert "secret-key-value" not in url  # the key travels only in the header


def test_segments_make_one_utterance_that_starts_where_its_first_segment_did() -> None:
    u = Utterances()
    assert u.feed(results("بكام", 3.2, 0.4, final=False)) == [Partial("بكام")]
    assert u.feed(results("بكام البكسل", 3.2, 0.9, final=True)) == []
    assert u.feed(results("تمانية", 4.1, 0.3, final=False)) == [Partial("بكام البكسل تمانية")]
    [final] = u.feed(results("تمانية برو", 4.1, 0.6, final=True, speech_final=True))
    assert isinstance(final, Final)
    assert (final.text, final.start_s, final.confidence) == ("بكام البكسل تمانية برو", 3.2, 0.9)
    assert final.end_s == pytest.approx(4.7)
    assert u.feed(results("", 5.0, 1.0, final=True, speech_final=True)) == []  # silence


def test_an_utterance_end_closes_what_endpointing_missed() -> None:
    u = Utterances()
    u.feed(results("Show me the Sony", 1.0, 1.1, final=True))
    assert u.feed({"type": "UtteranceEnd", "last_word_end": 2.1}) == [
        Final("Show me the Sony", start_s=1.0, end_s=2.1, confidence=0.9)
    ]
    assert u.feed({"type": "UtteranceEnd", "last_word_end": 2.1}) == []


def test_a_provider_error_message_is_a_model_error() -> None:
    with pytest.raises(ModelError):
        Utterances().feed({"type": "Error", "description": "bad language"})


# The adapter against a local WebSocket server that speaks Deepgram's listen messages.

Session = Callable[[ServerConnection], Awaitable[None]]


@asynccontextmanager
async def deepgram_server(
    session: Session, *, status: int | None = None
) -> AsyncIterator[tuple[str, list[dict[str, str]]]]:
    """Run `session` per connection (or answer the handshake with `status`); collect each
    handshake's path and headers."""
    seen: list[dict[str, str]] = []

    def handshake(connection: ServerConnection, request: Request) -> Response | None:
        seen.append(
            {"path": request.path, **{k.lower(): v for k, v in request.headers.raw_items()}}
        )
        return connection.respond(status, "no\n") if status else None

    async with serve(session, "127.0.0.1", 0, process_request=handshake) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}/v1/listen", seen


def stt(url: str, **kwargs: Any) -> DeepgramStt:
    return DeepgramStt(api_key="secret-key-value", url=url, connect_timeout_s=2, **kwargs)


CONFIG = SttConfig(language="en-US")


@pytest.mark.anyio
async def test_audio_flows_and_results_become_partials_and_finals() -> None:
    received: list[bytes | str] = []

    async def session(ws: ServerConnection) -> None:
        received.append(await ws.recv())  # the audio
        await ws.send(json.dumps(results("show me", 0.0, 0.5, final=False)))
        await ws.send(json.dumps(results("show me the Sony", 0.0, 1.0, final=True)))
        await ws.send(json.dumps({"type": "UtteranceEnd", "last_word_end": 1.0}))
        await ws.send(json.dumps({"type": "Metadata", "request_id": "r"}))  # ignored
        received.extend([message async for message in ws])  # Finalize, CloseStream

    async with deepgram_server(session) as (url, seen):
        stream = await stt(url).open(CONFIG)
        await stream.send_audio(b"\1\0" * 320)
        events = [await anext(aiter_ := stream.events()), await anext(aiter_)]
        await stream.end()
        await stream.close()
        assert [e async for e in aiter_] == []  # our own close ends the stream quietly

    assert events == [Partial("show me"), Final("show me the Sony", 0.0, 1.0, 0.9)]
    assert received == [b"\1\0" * 320, '{"type": "Finalize"}', '{"type": "CloseStream"}']
    [handshake] = seen
    assert handshake["authorization"] == "Token secret-key-value"
    assert "secret-key-value" not in handshake["path"]


@pytest.mark.anyio
async def test_a_paused_microphone_finishes_the_utterance_at_finalize() -> None:
    async def session(ws: ServerConnection) -> None:
        await ws.recv()  # audio
        await ws.send(json.dumps(results("where is", 0.0, 0.6, final=True)))
        assert json.loads(await ws.recv()) == {"type": "Finalize"}
        flushed = results("my order", 0.6, 0.5, final=True) | {"from_finalize": True}
        await ws.send(json.dumps(flushed))
        await ws.wait_closed()

    async with deepgram_server(session) as (url, _):
        stream = await stt(url).open(CONFIG)
        await stream.send_audio(b"\0\0" * 320)
        await stream.end()
        final = await anext(stream.events())
        await stream.close()

    assert final == Final("where is my order", 0.0, 1.1, 0.9)


@pytest.mark.anyio
async def test_an_idle_stream_is_kept_open() -> None:
    async def session(ws: ServerConnection) -> None:
        assert json.loads(await ws.recv()) == {"type": "KeepAlive"}
        await ws.send(json.dumps(results("still here", 0.0, 0.5, final=True, speech_final=True)))
        await ws.wait_closed()

    async with deepgram_server(session) as (url, _):
        stream = await stt(url, keepalive_s=0.05).open(CONFIG)
        final = await asyncio.wait_for(anext(stream.events()), 2)
        await stream.close()

    assert isinstance(final, Final) and final.text == "still here"


@pytest.mark.anyio
async def test_a_refused_key_is_a_rejected_model_error_with_its_status() -> None:
    async def session(ws: ServerConnection) -> None:
        raise AssertionError("never reached")

    async with deepgram_server(session, status=401) as (url, _):
        with pytest.raises(ModelError) as caught:
            await stt(url).open(CONFIG)

    assert (caught.value.kind, caught.value.status) == ("rejected", 401)
    assert "secret-key-value" not in str(caught.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("ending", "kind"),
    [
        ("error", "rejected"),  # the provider's Error message
        ("close_1011", "unavailable"),  # a fatal failure: a close frame, no Error message
        ("close_1000", "unavailable"),  # a normal close we did not ask for
    ],
)
async def test_a_stream_the_provider_ends_is_a_model_error(ending: str, kind: str) -> None:
    async def session(ws: ServerConnection) -> None:
        await ws.recv()
        await ws.send(json.dumps(results("half a", 0.0, 0.3, final=False)))
        if ending == "error":
            await ws.send(json.dumps({"type": "Error", "description": "bad", "variant": "x"}))
            await ws.wait_closed()
        else:
            await ws.close(int(ending[-4:]), "gone")

    async with deepgram_server(session) as (url, _):
        stream = await stt(url).open(CONFIG)
        await stream.send_audio(b"\0\0" * 320)
        events: list[Any] = []
        with pytest.raises(ModelError) as caught:
            async for event in stream.events():
                events.append(event)
        await stream.close()

    assert events == [Partial("half a")] and caught.value.kind == kind


@pytest.mark.parametrize(
    ("speech", "built"),
    [
        ({}, False),  # none named: no speech-to-text
        ({"stt_provider": "deepgram"}, False),  # named without a key: left out, logged
        ({"stt_provider": "deepgram", "stt_api_key": "dg-key-0123456789"}, True),
    ],
)
def test_the_app_builds_speech_to_text_only_when_configured(
    speech: dict[str, str], built: bool
) -> None:
    settings = Settings(_env_file=None, speech=speech)
    with TestClient(create_app(settings, FakeTextModel())) as client:
        state = client.app.state  # type: ignore[attr-defined]
        assert client.get("/health/ready").status_code == 200  # text serves either way
        assert isinstance(state.stt_port, DeepgramStt) is built
        assert state.tts_port is None  # so the cascade lane is not offered yet
