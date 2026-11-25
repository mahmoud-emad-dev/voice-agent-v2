"""Deepgram streaming speech-to-text (Nova-3) as an STTPort: one WebSocket per stream.

Protocol (v1/listen, checked 2026-11-23 against developers.deepgram.com: the listen-streaming
reference and the keyterm, utterance-end, finalize and keep-alive guides):
- Query: model, language (a pinned code such as "ar-EG", or "multi" for code switching;
  multi knows Arabic only as "ar"), linear16 / 16 kHz / mono, interim results (required by
  utterance_end_ms, whose minimum is 1000), endpointing (ms of silence that ends speech),
  vad_events, and one `keyterm` per boosted term (Nova-3; 500 tokens in all).
- Audio goes as binary frames. Text control messages: KeepAlive (the server closes after
  ~12 s without a frame; 3-5 s is the advised pace), Finalize (flush what was heard: the
  microphone paused; its last result carries `from_finalize`), CloseStream.
- Server messages: Results (`is_final` segments of an utterance; `speech_final` when the
  endpointing silence ended it; `start`/`duration` in stream seconds), UtteranceEnd (the
  word-gap fallback that also ends it), SpeechStarted, Metadata, Error. A fatal failure
  closes the socket without an Error message.
The key goes only into the Authorization header; it is never logged.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.ports import ModelError
from vagent.application.speech import Final, Partial, SttConfig, SttEvent

URL = "wss://api.deepgram.com/v1/listen"
RATE = 16000
KEEPALIVE_S = 4.0  # under the ~12 s idle close, in the advised 3-5 s


class DeepgramStt:
    def __init__(
        self,
        *,
        api_key: str,
        model: str = "nova-3",
        endpointing_ms: int = 300,
        utterance_end_ms: int = 1000,
        url: str = URL,
        connect_timeout_s: float = 10.0,
        keepalive_s: float = KEEPALIVE_S,
    ) -> None:
        self.model = model
        self._headers = {"Authorization": f"Token {api_key}"}
        self._endpointing_ms = endpointing_ms
        self._utterance_end_ms = utterance_end_ms
        self._url = url
        self._timeout_s = connect_timeout_s
        self._keepalive_s = keepalive_s

    def query(self, config: SttConfig) -> str:
        params: list[tuple[str, str]] = [
            ("model", self.model),
            ("language", config.language),
            ("encoding", "linear16"),
            ("sample_rate", str(RATE)),
            ("channels", "1"),
            ("interim_results", "true"),
            ("endpointing", str(self._endpointing_ms)),
            ("utterance_end_ms", str(self._utterance_end_ms)),
            ("vad_events", "true"),
        ]
        params += [("keyterm", term) for term in config.keyterms]
        return f"{self._url}?{urlencode(params)}"

    async def open(self, config: SttConfig) -> DeepgramStream:
        try:
            socket = await asyncio.wait_for(
                connect(
                    self.query(config),
                    additional_headers=self._headers,
                    open_timeout=self._timeout_s,
                ),
                self._timeout_s,
            )
        except TimeoutError as error:
            raise ModelError("timeout", f"no stream in {self._timeout_s}s") from error
        except InvalidStatus as error:
            status = error.response.status_code
            raise ModelError(
                error_kind_for_status(status), f"handshake {status}", status=status
            ) from error
        except (InvalidHandshake, OSError) as error:
            raise ModelError("unavailable", type(error).__name__) from error
        return DeepgramStream(socket, self._keepalive_s)


class DeepgramStream:
    rate = RATE

    def __init__(self, socket: ClientConnection, keepalive_s: float = KEEPALIVE_S) -> None:
        self._socket = socket
        self._closing = False
        self._utterances = Utterances()
        self._last_send = asyncio.get_running_loop().time()
        self._keepalive_s = keepalive_s
        self._keepalive = asyncio.create_task(self._keep_alive())

    async def send_audio(self, pcm: bytes) -> None:
        await self._send(pcm)

    async def end(self) -> None:
        await self._send(json.dumps({"type": "Finalize"}))

    async def events(self) -> AsyncIterator[SttEvent]:
        try:
            async for raw in self._socket:
                if isinstance(raw, str):
                    for event in self._utterances.feed(_decode(raw)):
                        yield event
        except ConnectionClosed as error:
            code = error.rcvd.code if error.rcvd else None
            raise ModelError("unavailable", f"closed {code}") from error
        if not self._closing:  # a normal close we did not ask for still ends the stream
            code = self._socket.close_code
            raise ModelError("unavailable", f"closed {code}")

    async def close(self) -> None:
        self._closing = True
        self._keepalive.cancel()
        with contextlib.suppress(ConnectionClosed):
            await self._socket.send(json.dumps({"type": "CloseStream"}))
        await self._socket.close()

    async def _send(self, data: str | bytes) -> None:
        self._last_send = asyncio.get_running_loop().time()
        try:
            await self._socket.send(data)
        except ConnectionClosed as error:
            raise ModelError("unavailable", "stream closed") from error

    async def _keep_alive(self) -> None:
        """The microphone may stop (paused): keep the stream open without audio."""
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(self._keepalive_s)
            if loop.time() - self._last_send >= self._keepalive_s:
                with contextlib.suppress(ModelError):
                    await self._send(json.dumps({"type": "KeepAlive"}))


class Utterances:
    """Deepgram messages -> Partial/Final utterances.

    An utterance is the run of `is_final` segments until `speech_final` (the endpointing
    silence), `from_finalize` (our Finalize: the microphone paused) or UtteranceEnd; its
    start is the first segment's `start`. Interim results show the words so far (finished
    segments plus the one still changing).
    """

    def __init__(self) -> None:
        self._done: list[str] = []
        self._start: float | None = None
        self._end: float | None = None
        self._confidence: list[float] = []

    def feed(self, message: dict[str, Any]) -> list[SttEvent]:
        kind = message.get("type")
        if kind == "Error":
            raise ModelError("rejected", str(message.get("description", ""))[:200])
        if kind == "UtteranceEnd":
            return self._finish()
        if kind != "Results":
            return []
        best = ((message.get("channel") or {}).get("alternatives") or [{}])[0]
        text = (best.get("transcript") or "").strip()
        if not message.get("is_final"):
            so_far = " ".join([*self._done, text]).strip()
            return [Partial(so_far)] if so_far else []
        if text:
            if self._start is None:
                self._start = float(message.get("start") or 0.0)
            self._end = float(message.get("start") or 0.0) + float(message.get("duration") or 0.0)
            self._done.append(text)
            if best.get("confidence") is not None:
                self._confidence.append(float(best["confidence"]))
        if message.get("speech_final") or message.get("from_finalize"):
            return self._finish()
        return []

    def _finish(self) -> list[SttEvent]:
        if not self._done:
            return []
        confidence = min(self._confidence) if self._confidence else None
        final = Final(" ".join(self._done), self._start, self._end, confidence)
        self._done, self._start, self._end, self._confidence = [], None, None, []
        return [final]


def _decode(raw: str) -> dict[str, Any]:
    try:
        message = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ModelError("malformed", "unreadable Deepgram message") from error
    if not isinstance(message, dict):
        raise ModelError("malformed", "Deepgram message is not an object")
    return message
