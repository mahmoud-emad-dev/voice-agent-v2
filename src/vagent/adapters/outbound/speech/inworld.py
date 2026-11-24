"""Inworld text-to-speech (TTS-2) as a TTSPort: one streaming HTTP request per spoken piece.

Protocol (POST /tts/v1/voice:stream, read 2026-11-24 from docs.inworld.ai: the streaming
synthesis guide and its API reference, generating-audio, multilingual):
- Auth: `Authorization: Basic <key>`, the key exactly as the provider's portal gives it (it is
  already Base64 credentials; it is not encoded again).
- Body: text (at most 4,000 UTF-16 units), voiceId, modelId, language (BCP-47; "ar" alone
  means ar-SA, "ar-EG" Egyptian), audioConfig {audioEncoding "PCM": headerless 16-bit
  little-endian mono, sampleRateHertz 8000-48000}, applyTextNormalization.
- Answer: newline-delimited JSON, one `{"result": {"audioContent": <base64>}}` per line, each
  decoded on its own; the end of the body ends the speech. A stream that started with 200 can
  still end in `{"error": {"code": <gRPC code>, "message": ...}}`; refusals before it starts
  are HTTP statuses with the same error object.
- Cancelling: closing the response stops it (already metered text is not refunded).

Why HTTP streaming and not the provider's WebSocket: the cascade asks for speech piece by
piece (TTSPort.speak), and the pooled HTTP connection is reused between pieces, so there is
no handshake per piece either. The WebSocket keeps one delivery across a whole reply (one
context per reply); using it means a reply-level port. Measure first-audio before choosing it.

The key goes only into the Authorization header; it is never logged.
"""

import base64
import binascii
import json
from collections.abc import AsyncGenerator
from typing import Any

import httpx2

from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.ports import ModelError, ModelErrorKind
from vagent.application.speech import TtsVoice

BASE_URL = "https://api.inworld.ai"
PATH = "/tts/v1/voice:stream"
# The rate the native lane plays too; the browser and LiveKit paths take what `rate` says.
RATE = 24000
_DETAIL_CHARS = 200

# Errors inside the stream carry gRPC status codes, not HTTP ones.
_GRPC_KINDS: dict[int, ModelErrorKind] = {
    4: "timeout",  # DEADLINE_EXCEEDED
    8: "rate_limited",  # RESOURCE_EXHAUSTED
    13: "unavailable",  # INTERNAL
    14: "unavailable",  # UNAVAILABLE
}


class InworldTts:
    rate = RATE

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "inworld-tts-2",
        voice: str = "Dennis",
        base_url: str = BASE_URL,
        connect_timeout_s: float = 5.0,
        read_timeout_s: float = 10.0,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self._voice = voice  # when the site names none; it speaks the language it is given
        # The read timeout bounds the wait for the first audio and every gap after it.
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Basic {api_key}"},
            timeout=httpx2.Timeout(read_timeout_s, connect=connect_timeout_s),
            transport=transport,
        )

    def body(self, text: str, voice: TtsVoice) -> dict[str, Any]:
        return {
            "text": text,
            "voiceId": voice.voice or self._voice,
            "modelId": self.model,
            "language": voice.language,
            "audioConfig": {"audioEncoding": "PCM", "sampleRateHertz": RATE},
            # The spoken form keeps digits ("3499 ريال"): the provider says them in the
            # language of the reply. Verify on first real call that "ON" costs no latency.
            "applyTextNormalization": "ON",
        }

    async def speak(self, text: str, voice: TtsVoice) -> AsyncGenerator[bytes]:
        if not text.strip():
            return
        odd = b""  # a chunk may in principle end inside a sample: keep its byte for the next
        try:
            async with self._client.stream("POST", PATH, json=self.body(text, voice)) as response:
                if response.status_code != 200:
                    await response.aread()
                    status = response.status_code
                    raise ModelError(
                        error_kind_for_status(status),
                        f"{PATH} {status} {_message(response.text)}".strip(),
                        status=status,
                    )
                async for line in response.aiter_lines():
                    if pcm := _audio(line):
                        pcm, odd = odd + pcm, b""
                        if len(pcm) % 2:
                            pcm, odd = pcm[:-1], pcm[-1:]
                        yield pcm
        except httpx2.TimeoutException as error:
            raise ModelError("timeout", f"{PATH} timed out") from error
        except httpx2.HTTPError as error:
            raise ModelError("unavailable", type(error).__name__) from error

    async def aclose(self) -> None:
        await self._client.aclose()


def _audio(line: str) -> bytes:
    """The PCM in one line of the stream; an error line raises ModelError."""
    if not line.strip():
        return b""
    try:
        message = json.loads(line)
    except json.JSONDecodeError as error:
        raise ModelError("malformed", "unreadable speech stream line") from error
    if not isinstance(message, dict):
        raise ModelError("malformed", "speech stream line is not an object")
    if failure := message.get("error"):
        code = failure.get("code") if isinstance(failure, dict) else None
        kind = _GRPC_KINDS.get(code, "rejected") if isinstance(code, int) else "rejected"
        raise ModelError(kind, f"stream error {code} {_message(line)}".strip())
    audio = (message.get("result") or {}).get("audioContent")
    if not audio:
        return b""  # usage or timestamps only
    try:
        return base64.b64decode(audio, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ModelError("malformed", "audio is not base64") from error


def _message(raw: str) -> str:
    """The provider's short error message ({"error": {...}} or a bare {"code", "message"})."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error", payload)
    message = error.get("message") if isinstance(error, dict) else None
    return str(message)[:_DETAIL_CHARS] if message else ""
