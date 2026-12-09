"""Gemini Live as a RealtimeVoicePort: one WebSocket per provider connection.

Protocol (Live API v1beta BidiGenerateContent, checked 2026-11-13, see docs/adr/0011):
- setup: model, AUDIO responses, the voice and its language, the system instruction, the
  tools, transcription of both sides (the visitor's hinted to Arabic and English), the
  turn-detection settings, session resumption, a sliding context window. The server
  answers `setupComplete`.
- An application session's earlier turns go in once as `clientContent` without
  `turnComplete`, so the model has the conversation but does not answer it. A resumed
  provider session already has them and gets nothing.
- A page the visitor moves to mid-call goes in the same way (`clientContent`, one user turn,
  no `turnComplete`), between turns: client content interrupts a reply being generated.
- Visitor audio goes as `realtimeInput.audio` (base64 16 kHz PCM); `audioStreamEnd` when the
  microphone pauses. The provider detects speech and ends turns itself.
- Server messages: `serverContent` (model audio in `modelTurn.parts[].inlineData`, the two
  transcripts, `interrupted`, `generationComplete`, `turnComplete`), `toolCall`,
  `toolCallCancellation`, `usageMetadata`, `sessionResumptionUpdate`, `goAway`.
- A declaration marked non-blocking is declared NON_BLOCKING: the model keeps talking and
  listening while the call runs. Its replies carry `scheduling` (WHEN_IDLE, SILENT) and
  `willContinue` for an interim one (checked live 2026-12-17). The provider does NOT cancel
  such a call when the visitor changes the subject: dropping it is the application's job.
- Tools are BLOCKING by default: the model waits for our result before it speaks about it, so
  it cannot fill a slow shop answer with invented facts (measured in the P8 smoke).
- Errors are WebSocket close codes (1007 invalid, 1008 policy or auth, 1011 internal or
  quota): mapped to ModelError kinds like the text adapter.
"""

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import numpy as np
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from vagent.adapters.outbound.llm.gemini_live import decode, function_declaration, kind_for_close
from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.ports import ModelError, ToolCall, ToolReply
from vagent.application.realtime import (
    AudioOut,
    GenerationDone,
    GoAway,
    InputText,
    Interrupted,
    OutputText,
    RealtimeEvent,
    Resumable,
    ToolCalls,
    ToolsCancelled,
    TurnDone,
    VoiceSetup,
    VoiceUsage,
)

INPUT_RATE = 16000  # the provider's native input rate
OUTPUT_RATE = 24000  # what it always sends
_SENSITIVITY = {"high": "HIGH", "low": "LOW"}
# The languages the agent speaks (D-094), as hints for the provider's input transcription.
# Without them it detects the language per utterance: a short Gulf phrase ("زين زين", "أبغى")
# came back as German or Spanish in every run and the reply followed it ("I speak only Arabic
# and English" to an Arabic speaker); with the hints both were right in every run.
HEARD_LANGUAGES = ("ar", "en")


class GeminiLiveVoice:
    protocol = "gemini_live"

    def __init__(
        self,
        *,
        url: str,
        api_key: str,
        connect_timeout_s: float = 10.0,
        tool_behavior: str = "BLOCKING",
    ) -> None:
        self._url = url
        # The key goes only into this header; it is never logged or sent to a browser.
        self._headers = {"x-goog-api-key": api_key}
        self._timeout_s = connect_timeout_s
        self._behavior = tool_behavior

    async def open(self, setup: VoiceSetup) -> GeminiLiveConnection:
        socket: ClientConnection | None = None
        try:
            async with asyncio.timeout(self._timeout_s):
                socket = await connect(
                    self._url,
                    additional_headers=self._headers,
                    open_timeout=self._timeout_s,
                    max_size=None,  # audio frames can exceed the 1 MiB default
                )
                await socket.send(json.dumps({"setup": self._setup(setup)}, ensure_ascii=False))
                if "setupComplete" not in decode(await socket.recv()):
                    raise ModelError("malformed", "the session did not confirm the setup")
                if setup.history and setup.resume is None:
                    await socket.send(json.dumps(_history(setup), ensure_ascii=False))
        except TimeoutError as error:
            await _close(socket)
            raise ModelError("timeout", f"no session in {self._timeout_s}s") from error
        except ConnectionClosed as error:
            raise _closed(error) from error
        except InvalidStatus as error:
            status = error.response.status_code
            raise ModelError(
                error_kind_for_status(status), f"handshake {status}", status=status
            ) from error
        except (InvalidHandshake, OSError) as error:
            await _close(socket)
            raise ModelError("unavailable", type(error).__name__) from error
        except BaseException:
            await _close(socket)
            raise
        return GeminiLiveConnection(socket, self._behavior)

    def _setup(self, setup: VoiceSetup) -> dict[str, Any]:
        profile = setup.profile
        speech: dict[str, Any] = {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": profile.voice}}
        }
        if profile.language_code:
            speech["languageCode"] = profile.language_code
        detection: dict[str, Any] = {}
        if profile.end_silence_ms is not None:
            detection["silenceDurationMs"] = profile.end_silence_ms
        if profile.start_sensitivity:
            detection["startOfSpeechSensitivity"] = (
                f"START_SENSITIVITY_{_SENSITIVITY[profile.start_sensitivity]}"
            )
        if profile.start_padding_ms is not None:
            detection["prefixPaddingMs"] = profile.start_padding_ms
        if profile.end_sensitivity:
            detection["endOfSpeechSensitivity"] = (
                f"END_SENSITIVITY_{_SENSITIVITY[profile.end_sensitivity]}"
            )
        generation: dict[str, Any] = {"responseModalities": ["AUDIO"], "speechConfig": speech}
        if profile.thinking:
            generation["thinkingConfig"] = {"thinkingLevel": profile.thinking.upper()}
        body: dict[str, Any] = {
            "model": f"models/{profile.model}",
            "generationConfig": generation,
            "systemInstruction": {"parts": [{"text": setup.system}]},
            "inputAudioTranscription": {"languageCodes": list(HEARD_LANGUAGES)},
            "outputAudioTranscription": {},
            # Always ask for handles: they let a dropped connection resume the provider
            # session; without one the application rebuilds it from its own state.
            "sessionResumption": {"handle": setup.resume} if setup.resume else {},
            "contextWindowCompression": {"slidingWindow": {}},
        }
        if detection:
            body["realtimeInputConfig"] = {"automaticActivityDetection": detection}
        if profile.heard_words:
            body["inputAudioTranscription"]["customVocabulary"] = list(profile.heard_words)
        if setup.tools:
            declarations = [
                function_declaration(d, self._behavior if d.blocking else "NON_BLOCKING")
                for d in setup.tools
            ]
            body["tools"] = [{"functionDeclarations": declarations}]
        return body


class GeminiLiveConnection:
    input_rate = INPUT_RATE
    output_rate = OUTPUT_RATE

    def __init__(self, socket: ClientConnection, behavior: str) -> None:
        self._socket = socket
        self._behavior = behavior

    async def send_audio(self, pcm: bytes) -> None:
        chunk = {"data": base64.b64encode(pcm).decode(), "mimeType": f"audio/pcm;rate={INPUT_RATE}"}
        await self._send({"realtimeInput": {"audio": chunk}})

    async def end_audio(self) -> None:
        await self._send({"realtimeInput": {"audioStreamEnd": True}})

    async def send_tool_replies(self, replies: Sequence[ToolReply]) -> None:
        responses: list[dict[str, Any]] = []
        for reply in replies:
            response: dict[str, Any] = {
                "id": reply.call_id,
                "name": reply.name,
                "response": dict(reply.content),
            }
            if reply.when != "now":
                response["scheduling"] = "SILENT" if reply.when == "silent" else "WHEN_IDLE"
                response["willContinue"] = not reply.final
            elif self._behavior == "NON_BLOCKING":
                # The model was free to talk meanwhile: speak about the result once idle.
                response["scheduling"] = "WHEN_IDLE"
            responses.append(response)
        await self._send({"toolResponse": {"functionResponses": responses}})

    async def send_note(self, text: str) -> None:
        await self._send({"realtimeInput": {"text": text}})

    async def add_context(self, text: str) -> None:
        # The same message the history goes in with at open: a user turn without
        # turnComplete is kept in the context and not answered. Client content cuts a reply
        # being generated, so the application sends it between turns.
        turn = {"role": "user", "parts": [{"text": text}]}
        await self._send({"clientContent": {"turns": [turn], "turnComplete": False}})

    async def events(self) -> AsyncIterator[RealtimeEvent]:
        try:
            async for raw in self._socket:
                for event in parse(decode(raw)):
                    yield event
        except ConnectionClosed as error:
            raise _closed(error) from error
        # A normal close (ours, or the server's 1000) just ends the stream.

    async def close(self) -> None:
        await self._socket.close()

    async def _send(self, message: dict[str, Any]) -> None:
        try:
            await self._socket.send(json.dumps(message, ensure_ascii=False))
        except ConnectionClosed as error:
            raise _closed(error) from error


def _quieter(pcm: bytes) -> bytes:
    """The reply at half its amplitude (-6 dB). Gemini Live sends speech normalized to about
    -0.7 dBFS peak, -14 dBFS RMS (measured on gemini-4-live, 2026-11-21): loud next to other
    audio on a phone, and WebRTC's Opus overshoots it into clipped samples at the visitor.
    -6 dB leaves headroom and a usual speech level (about -20 dBFS RMS)."""
    return (np.frombuffer(pcm, dtype="<i2") >> 1).astype("<i2").tobytes()


def parse(message: dict[str, Any]) -> list[RealtimeEvent]:
    """The application events in one server message, in the order they apply."""
    events: list[RealtimeEvent] = []
    content = message.get("serverContent") or {}
    if content.get("interrupted"):
        events.append(Interrupted())
    for part in (content.get("modelTurn") or {}).get("parts") or []:
        data = (part.get("inlineData") or {}).get("data")
        if data:
            events.append(AudioOut(_quieter(base64.b64decode(data))))
    if text := (content.get("inputTranscription") or {}).get("text"):
        events.append(InputText(text))
    if text := (content.get("outputTranscription") or {}).get("text"):
        events.append(OutputText(text))
    if content.get("generationComplete"):
        events.append(GenerationDone())
    if content.get("turnComplete"):
        events.append(TurnDone())
    if "toolCall" in message:
        calls = message["toolCall"].get("functionCalls") or []
        events.append(
            ToolCalls(
                tuple(
                    ToolCall(c.get("id") or f"call_{i}", c.get("name", ""), c.get("args") or {})
                    for i, c in enumerate(calls)
                )
            )
        )
    if "toolCallCancellation" in message:
        ids = message["toolCallCancellation"].get("ids") or []
        events.append(ToolsCancelled(tuple(str(i) for i in ids)))
    if usage := _usage(message.get("usageMetadata")):
        events.append(usage)
    update = message.get("sessionResumptionUpdate") or {}
    if update.get("resumable") and update.get("newHandle"):
        events.append(Resumable(update["newHandle"]))
    if "goAway" in message:
        events.append(GoAway(_seconds(message["goAway"].get("timeLeft"))))
    return events


def _usage(raw: dict[str, Any] | None) -> VoiceUsage | None:
    if not raw or raw.get("promptTokenCount") is None:
        return None

    def audio(details: Any) -> int:
        return sum(d.get("tokenCount", 0) for d in details or [] if d.get("modality") == "AUDIO")

    return VoiceUsage(
        input_tokens=raw["promptTokenCount"],
        # Thinking tokens are billed as output.
        output_tokens=(raw.get("responseTokenCount") or 0) + (raw.get("thoughtsTokenCount") or 0),
        input_audio_tokens=audio(raw.get("promptTokensDetails")),
        output_audio_tokens=audio(raw.get("responseTokensDetails")),
        cached_input_tokens=raw.get("cachedContentTokenCount") or 0,
    )


def _seconds(value: Any) -> float | None:
    """A protobuf duration as JSON ("12.5s")."""
    if isinstance(value, str) and value.endswith("s"):
        try:
            return float(value[:-1])
        except ValueError:
            return None
    return None


def _history(setup: VoiceSetup) -> dict[str, Any]:
    turns = [
        {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
        for m in setup.history
    ]
    return {"clientContent": {"turns": turns, "turnComplete": False}}


def _closed(error: ConnectionClosed) -> ModelError:
    code = error.rcvd.code if error.rcvd else None
    reason = error.rcvd.reason if error.rcvd else ""
    return ModelError(kind_for_close(code, reason), f"closed {code}: {reason[:200]}")


async def _close(socket: ClientConnection | None) -> None:
    if socket is not None:
        await socket.close()
