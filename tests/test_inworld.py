"""Inworld streaming TTS: the request it sends, its streamed answer against a local fake (no
network), its failures, cancelling, and when the app builds it. The provider itself is
measured by the TTS evaluation script (evals/voice/tts_script.yaml), not here."""

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from vagent.adapters.inbound.http.voice import voice_lane
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.speech.deepgram import DeepgramStt
from vagent.adapters.outbound.speech.inworld import InworldTts
from vagent.application.ports import ModelError
from vagent.application.speech import TtsVoice
from vagent.config import Settings
from vagent.main import create_app

KEY = "aW53b3JsZC1rZXk6c2VjcmV0"  # the portal's Base64 credentials, sent as they are
SAUDI = TtsVoice(voice=None, language="ar-SA")


def audio_line(pcm: bytes) -> bytes:
    content = base64.b64encode(pcm).decode()
    return json.dumps({"result": {"audioContent": content, "usage": {}}}).encode() + b"\n"


class Answer(httpx2.AsyncByteStream):
    """A streamed answer: each part is sent once the test lets it go (None: wait for `go`)."""

    def __init__(self, parts: list[bytes | None]) -> None:
        self.parts = parts
        self.go = asyncio.Event()
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            if part is None:
                await self.go.wait()
            else:
                yield part

    async def aclose(self) -> None:
        self.closed = True


def tts(answer: Callable[[httpx2.Request], httpx2.Response]) -> InworldTts:
    return InworldTts(api_key=KEY, transport=httpx2.MockTransport(answer))


def test_the_request_asks_for_24_khz_pcm_in_the_voice_language() -> None:
    body = InworldTts(api_key=KEY).body("تمام، هذا هو", SAUDI)
    assert body["language"] == "ar-SA" and body["modelId"] == "inworld-tts-2"
    assert body["voiceId"] == "Dennis"  # the deployment's voice when the site names none
    assert body["audioConfig"] == {"audioEncoding": "PCM", "sampleRateHertz": 24000}
    named = InworldTts(api_key=KEY).body("hi", TtsVoice(voice="Ashley", language="en-US"))
    assert named["voiceId"] == "Ashley"


@pytest.mark.anyio
async def test_chunks_are_yielded_in_order_as_they_arrive() -> None:
    stream = Answer([audio_line(b"\1\0\2"), None, audio_line(b"\0"), b"\n", audio_line(b"\3\0")])
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, stream=stream)

    speech = tts(answer).speak("Hello there.", TtsVoice(voice=None, language="en-US"))
    first = await anext(speech)
    assert not stream.go.is_set()  # the first audio came before the rest was sent
    stream.go.set()
    rest = [pcm async for pcm in speech]

    # Whole 16-bit samples only: a byte cut off one chunk starts the next.
    assert [first, *rest] == [b"\1\0", b"\2\0", b"\3\0"]
    [request] = seen
    assert request.url.path == "/tts/v1/voice:stream"
    assert request.headers["authorization"] == f"Basic {KEY}"
    assert KEY not in str(request.url) and KEY not in request.content.decode()
    assert json.loads(request.content)["text"] == "Hello there."


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, b'{"error":{"code":16,"message":"Unauthenticated"}}', "rejected"),
        (429, b'{"error":{"code":8,"message":"Too many requests"}}', "rate_limited"),
        (503, b"upstream down", "unavailable"),
    ],
)
async def test_a_refused_request_is_a_model_error_with_its_status(
    status: int, body: bytes, kind: str
) -> None:
    speech = tts(lambda request: httpx2.Response(status, content=body))
    with pytest.raises(ModelError) as caught:
        [pcm async for pcm in speech.speak("مرحبا", SAUDI)]
    assert (caught.value.kind, caught.value.status) == (kind, status)
    assert KEY not in str(caught.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("ending", "kind"),
    [
        (b'{"error":{"code":8,"message":"Too many concurrent requests"}}\n', "rate_limited"),
        (b'{"error":{"code":3,"message":"Invalid request"}}\n', "rejected"),
        (b"<html>bad gateway</html>\n", "malformed"),
    ],
)
async def test_a_stream_that_ends_in_an_error_is_a_model_error(ending: bytes, kind: str) -> None:
    speech = tts(lambda r: httpx2.Response(200, stream=Answer([audio_line(b"\0\0"), ending])))
    got: list[bytes] = []
    with pytest.raises(ModelError) as caught:
        async for pcm in speech.speak("مرحبا", SAUDI):
            got.append(pcm)
    assert got == [b"\0\0"] and caught.value.kind == kind  # audio already sent stays sent


@pytest.mark.anyio
async def test_a_provider_that_stops_answering_is_a_timeout() -> None:
    def silent(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("no audio in time", request=request)

    with pytest.raises(ModelError) as caught:
        [pcm async for pcm in tts(silent).speak("مرحبا", SAUDI)]
    assert caught.value.kind == "timeout"


@pytest.mark.anyio
async def test_cancelling_mid_reply_closes_the_request() -> None:
    stream = Answer([audio_line(b"\0\0"), None, audio_line(b"\1\0")])
    speech = tts(lambda r: httpx2.Response(200, stream=stream)).speak("long reply", SAUDI)
    await anext(speech)

    waiting = asyncio.ensure_future(anext(speech))  # waits for audio that never comes
    await asyncio.sleep(0.01)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    assert stream.closed


@pytest.mark.anyio
async def test_stopping_the_iteration_closes_the_request() -> None:
    stream = Answer([audio_line(b"\0\0"), None, audio_line(b"\1\0")])
    speech = tts(lambda r: httpx2.Response(200, stream=stream)).speak("long reply", SAUDI)
    await anext(speech)
    await speech.aclose()
    assert stream.closed


SITE = """
[talk]
tenant_id = "talk"
name = "Talk"
kind = "online shop"
country = "SA"
currency = "SAR"
primary_language = "ar"
tone = "brief"
capabilities = ["help"]

[talk.voice]
language_code = "ar-SA"
lane = "cascade"
"""


@pytest.mark.parametrize(
    ("speech", "built", "lane"),
    [
        ({}, False, None),  # none named
        ({"tts_provider": "inworld"}, False, None),  # named without a key: left out, logged
        ({"tts_provider": "inworld", "tts_api_key": KEY}, True, None),  # no speech-to-text
        (
            {
                "tts_provider": "inworld",
                "tts_api_key": KEY,
                "stt_provider": "deepgram",
                "stt_api_key": "dg-key-0123456789",
            },
            True,
            "cascade",
        ),
    ],
)
def test_the_cascade_lane_is_offered_once_both_speech_providers_are_configured(
    tmp_path: Path, speech: dict[str, str], built: bool, lane: str | None
) -> None:
    sites = tmp_path / "sites.toml"
    sites.write_text(SITE, encoding="utf-8")
    settings = Settings(
        _env_file=None,
        speech=speech,
        voice={"sites": ["talk"]},
        sites={"extra_file": sites},
        observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        state: Any = client.app.state  # type: ignore[attr-defined]
        assert client.get("/health/ready").status_code == 200  # text serves either way
        assert isinstance(state.tts_port, InworldTts) is built
        assert isinstance(state.stt_port, DeepgramStt) is ("stt_provider" in speech)
        assert voice_lane(state.sites["talk"], state) == lane
