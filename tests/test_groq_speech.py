"""The Groq challenger's own logic: its endpointing over the microphone stream, and how a
reply is cut for its 200-character speech requests. The provider is measured by the STT
microbench (local evidence), not here."""

import numpy as np
import pytest

from vagent.adapters.outbound.speech.groq import (
    MAX_TTS_CHARS,
    GroqWhisperStt,
    pcm_of,
    tts_parts,
    wav,
    whisper_prompt,
)
from vagent.application.speech import Final, SttConfig

pytestmark = pytest.mark.anyio


def tone(ms: int) -> bytes:
    t = np.arange(16 * ms) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 8000).astype("<i2").tobytes()


def quiet(ms: int) -> bytes:
    return b"\0\0" * 16 * ms


class EchoStt(GroqWhisperStt):
    """Answers each utterance with its length instead of calling the provider."""

    def __init__(self) -> None:
        super().__init__(api_key="unused", end_silence_ms=400, min_speech_ms=200)
        self.sent: list[int] = []

    async def transcribe(self, pcm: bytes, config: SttConfig) -> str:
        self.sent.append(len(pcm))
        return f"{len(pcm) // 32} ms"


async def test_utterances_end_after_the_silence_and_clicks_are_never_sent() -> None:
    stt = EchoStt()
    stream = await stt.open(SttConfig(language="ar-EG"))
    for chunk in (quiet(500), tone(800), quiet(600), tone(60), quiet(600), tone(400)):
        await stream.send_audio(chunk)
    await stream.end()  # the microphone paused mid-utterance: it is finished now
    await stream.close()
    finals = [event async for event in stream.events() if isinstance(event, Final)]

    # Two utterances (the 60 ms click was never sent), each placed in the stream.
    assert len(stt.sent) == 2 and len(finals) == 2
    first, second = finals
    assert first.start_s == pytest.approx(0.32, abs=0.03)  # 180 ms of pre-roll kept
    assert first.end_s == pytest.approx(1.3, abs=0.03)
    assert second.start_s == pytest.approx(2.38, abs=0.03)  # 2.56 s, less its pre-roll


def test_a_reply_is_cut_for_the_speech_requests_never_inside_a_word() -> None:
    reply = "سماعة أورا إيربودز برو سعرها 999 ريال بدل 1299. " * 3 + "كلمة" * 70
    parts = tts_parts(reply)
    assert all(len(p) <= MAX_TTS_CHARS for p in parts)
    assert "".join(parts).replace(" ", "") == reply.replace(" ", "")
    assert tts_parts("Short one. Two!") == ["Short one. Two!"]  # one request when it fits


def test_keyterms_become_a_bounded_prompt_and_wav_round_trips() -> None:
    prompt = whisper_prompt([f"Brand {i}" for i in range(500)])
    assert prompt.startswith("Brand 0, Brand 1") and len(prompt) <= 600
    pcm = tone(100)
    assert pcm_of(wav(pcm, 24000), 24000) == pcm
    assert len(pcm_of(wav(pcm, 48000), 24000)) == len(pcm) // 2  # resampled to the port's rate


def test_a_streamed_wav_with_placeholder_sizes_is_read_to_its_end() -> None:
    """The speech engine answers with a streamed WAV: its RIFF and data sizes are 0xFFFFFFFF."""
    pcm = tone(300)
    data = bytearray(wav(pcm, 24000))
    data[4:8] = data[40:44] = b"\xff\xff\xff\xff"
    assert pcm_of(bytes(data), 24000) == pcm


async def test_a_refusal_names_the_limit_and_never_the_organization() -> None:
    import httpx2

    from vagent.adapters.outbound.speech.groq import _Http
    from vagent.application.ports import ModelError

    body = '{"error":{"message":"Limit reached in organization `org_X`: requests per day (RPD)"}}'
    http = _Http("unused", "https://example.invalid", 5.0)
    http._client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda request: httpx2.Response(429, text=body)),
        base_url="https://example.invalid",
    )
    with pytest.raises(ModelError) as refused:
        await http.post("/audio/speech", json={})
    assert refused.value.kind == "rate_limited"
    assert "RPD" in str(refused.value) and "org_X" not in str(refused.value)
