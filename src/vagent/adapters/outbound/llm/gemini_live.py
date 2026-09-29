"""Temporary text use of a Gemini Live model: one Live WebSocket session per turn.

This is not the realtime voice integration. It lets a Live model answer text turns through
TextModelPort so it can be evaluated next to text models (its records carry lane "live").
The realtime channel comes later with its own session design, built for Live's nature
(streaming audio, interruptions, long sessions); this adapter stays deliberately small.

The Live API is a bidirectional session meant for voice. Here it answers one text turn:
setup (model, system instruction) -> the bounded history and the user message as
`clientContent` -> the reply. Protocol quirks handled here:

- Live models only answer in audio (asking for TEXT output closes the session with 1007), so
  the reply text is the model's own transcript of its audio (`outputAudioTranscription`).
  Only the transcript is read: audio frames and thought parts in `modelTurn` are skipped.
- Output tokens are audio tokens (about 25 per second of speech) plus thinking tokens, and
  `maxOutputTokens` counts them all: a cap sized for text cuts a spoken reply off mid-sentence.
- Transcript chunks arrive at about the pace of speech, so the full reply takes seconds.
  Time to first token is the first transcript text; the reply is complete at
  `generationComplete`. Usage comes with `turnComplete`, which can follow seconds later
  while the server waits for playback, so usage is awaited only for a short grace period.
- Errors arrive as WebSocket close codes: 1007 invalid request, 1008 policy or auth,
  1011 internal error or quota ("exceeded your current quota").
"""

import asyncio
import json
import time
from collections.abc import Sequence
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.ports import ModelError, ModelErrorKind, ModelResponse
from vagent.domain.turns import Message, ModelInfo, ModelTiming, Usage


class GeminiLiveTextModel:
    def __init__(
        self,
        *,
        route: str,
        model_id: str,
        url: str,
        api_key: str,
        max_output_tokens: int,
        timeout_s: float,
        usage_grace_s: float = 3.0,
    ) -> None:
        self.info = ModelInfo(route=route, protocol="gemini_live", model_id=model_id, lane="live")
        self._url = url
        # The key goes only into this header; it is never logged or returned.
        self._headers = {"x-goog-api-key": api_key}
        self._max_output_tokens = max_output_tokens
        self._timeout_s = timeout_s
        self._usage_grace_s = usage_grace_s

    async def aclose(self) -> None:
        return None  # a session per turn: nothing stays open between turns

    async def generate(self, system: str, messages: Sequence[Message]) -> ModelResponse:
        model_id = self.info.model_id
        started = time.perf_counter()
        try:
            async with (
                asyncio.timeout(self._timeout_s),
                connect(
                    self._url,
                    additional_headers=self._headers,
                    open_timeout=self._timeout_s,
                    max_size=None,  # audio frames can exceed the 1 MiB default
                ) as session,
            ):
                await self._open(session, model_id, system)
                connected = time.perf_counter()
                await session.send(json.dumps(_client_content(messages), ensure_ascii=False))
                return await self._read_reply(session, model_id, started, connected)
        except TimeoutError as error:
            raise ModelError("timeout", f"no complete answer in {self._timeout_s}s") from error
        except ConnectionClosed as error:
            code = error.rcvd.code if error.rcvd else None
            reason = error.rcvd.reason if error.rcvd else ""
            raise ModelError(
                _kind_for_close(code, reason), f"closed {code}: {reason[:200]}"
            ) from error
        except InvalidStatus as error:
            status = error.response.status_code
            raise ModelError(
                error_kind_for_status(status), f"handshake {status}", status=status
            ) from error
        except (InvalidHandshake, OSError) as error:
            raise ModelError("unavailable", type(error).__name__) from error

    async def _open(self, session: ClientConnection, model_id: str, system: str) -> None:
        setup = {
            "model": f"models/{model_id}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "maxOutputTokens": self._max_output_tokens,
            },
            "systemInstruction": {"parts": [{"text": system}]},
            "outputAudioTranscription": {},
        }
        await session.send(json.dumps({"setup": setup}, ensure_ascii=False))
        if "setupComplete" not in _decode(await session.recv()):
            raise ModelError("malformed", "the session did not confirm the setup")

    async def _read_reply(
        self, session: ClientConnection, model_id: str, started: float, connected: float
    ) -> ModelResponse:
        parts: list[str] = []
        first: float | None = None
        complete: float | None = None
        usage: dict[str, Any] | None = None
        while True:
            if complete is None:
                raw = await session.recv()
            else:
                # The reply is complete; wait briefly for usage, which comes with turnComplete.
                remaining = self._usage_grace_s - (time.perf_counter() - complete)
                try:
                    raw = await asyncio.wait_for(session.recv(), max(remaining, 0))
                except TimeoutError:
                    break
            message = _decode(raw)
            content = message.get("serverContent") or {}
            text = (content.get("outputTranscription") or {}).get("text")
            if text:
                first = first or time.perf_counter()
                parts.append(text)
            usage = message.get("usageMetadata") or usage
            if content.get("generationComplete") or content.get("interrupted"):
                complete = complete or time.perf_counter()
            if content.get("turnComplete"):
                complete = complete or time.perf_counter()
                break

        reply = "".join(parts).strip()
        if not reply:
            raise ModelError("malformed", "no transcript text in the reply")
        return ModelResponse(
            text=reply,
            usage=_usage(usage),
            timing=ModelTiming(
                ttft_ms=_ms(started, first),
                generation_ms=_ms(first, complete),
                total_ms=_ms(started, complete) or 0.0,
                connect_ms=_ms(started, connected),
            ),
            reported_model=model_id,
            finish_reason="stop",
        )


def _client_content(messages: Sequence[Message]) -> dict[str, Any]:
    turns = [
        {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
        for m in messages
    ]
    return {"clientContent": {"turns": turns, "turnComplete": True}}


def _decode(raw: str | bytes) -> dict[str, Any]:
    try:
        message = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ModelError("malformed", "unreadable Live message") from error
    if not isinstance(message, dict):
        raise ModelError("malformed", "Live message is not an object")
    return message


def _kind_for_close(code: int | None, reason: str) -> ModelErrorKind:
    if code == 1011 and "quota" in reason.lower():
        return "rate_limited"
    if code in (1007, 1008):
        return "rejected"
    return "unavailable"


def _usage(raw: dict[str, Any] | None) -> Usage | None:
    if not raw or raw.get("promptTokenCount") is None or raw.get("responseTokenCount") is None:
        return None
    # Thinking tokens are billed as output.
    output = raw["responseTokenCount"] + (raw.get("thoughtsTokenCount") or 0)
    return Usage(
        input_tokens=raw["promptTokenCount"],
        output_tokens=output,
        cached_input_tokens=raw.get("cachedContentTokenCount") or 0,
    )


def _ms(start: float | None, end: float | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start) * 1000, 1)
