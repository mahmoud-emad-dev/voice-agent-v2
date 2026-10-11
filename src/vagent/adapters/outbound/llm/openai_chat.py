"""Adapter for the OpenAI-compatible Chat Completions protocol (Groq, OpenRouter, and others).

One adapter per protocol, not per provider: the base URL and model id are settings.
It always streams, so every turn measures time to first token on the path we ship; the
public API still returns one JSON result.

Protocol quirks handled here:
- usage arrives in the last chunk with `stream_options.include_usage`; Groq also sends it
  under `x_groq.usage`.
- reasoning models may stream `delta.reasoning` before any content. TTFT counts the first
  visible content, because that is what a visitor (or a TTS engine) waits for.
- an error can arrive inside a 200 stream as an `error` object.
"""

import asyncio
import json
import time
from collections.abc import Sequence
from typing import Any

import httpx2

from vagent.application.ports import (
    ModelError,
    ModelErrorKind,
    ModelResponse,
    TextSink,
    ToolHandler,
)
from vagent.domain.turns import Message, ModelInfo, ModelTiming, Usage

_ERROR_DETAIL_CHARS = 300


def error_kind_for_status(status: int) -> ModelErrorKind:
    if status == 429:
        return "rate_limited"
    if status in (408, 504):
        return "timeout"
    if status >= 500:
        return "unavailable"
    return "rejected"


class OpenAIChatModel:
    def __init__(
        self,
        *,
        route: str,
        model_id: str,
        base_url: str,
        api_key: str,
        temperature: float,
        max_output_tokens: int,
        timeout_s: float,
        reasoning_effort: str | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.info = ModelInfo(route=route, protocol="openai_chat", model_id=model_id)
        self._timeout_s = timeout_s
        self._params: dict[str, Any] = {
            "model": model_id,
            "temperature": temperature,
            "max_tokens": max_output_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if reasoning_effort:
            self._params["reasoning_effort"] = reasoning_effort
        # The key goes only into this header; it is never logged or returned.
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
            transport=transport,
        )

    async def generate(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: ToolHandler | None = None,
        on_text: TextSink | None = None,
    ) -> ModelResponse:
        if tools is not None:
            raise ModelError("rejected", "tool calling is not wired for this adapter yet")
        body = self._params | {
            "messages": [
                {"role": "system", "content": system},
                *({"role": m.role, "content": m.content} for m in messages),
            ]
        }
        started = time.perf_counter()
        try:
            # One deadline for the whole answer; per-read timeouts alone would let a
            # slowly dripping stream run far past it.
            async with asyncio.timeout(self._timeout_s):
                return await self._stream(body, started, on_text)
        except TimeoutError as error:
            raise ModelError("timeout", f"no complete answer in {self._timeout_s}s") from error
        except httpx2.TimeoutException as error:
            raise ModelError("timeout", type(error).__name__) from error
        except httpx2.TransportError as error:
            raise ModelError("unavailable", type(error).__name__) from error

    async def _stream(
        self, body: dict[str, Any], started: float, on_text: TextSink | None
    ) -> ModelResponse:
        parts: list[str] = []
        first: float | None = None
        usage: dict[str, Any] | None = None
        reported_model: str | None = None
        finish_reason: str | None = None

        async with self._client.stream("POST", "/chat/completions", json=body) as response:
            if response.status_code != 200:
                detail = (await response.aread()).decode(errors="replace")[:_ERROR_DETAIL_CHARS]
                raise ModelError(
                    error_kind_for_status(response.status_code), detail, status=response.status_code
                )
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue  # blank separators, comments and keep-alives
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = _parse_chunk(data)
                reported_model = chunk.get("model") or reported_model
                usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage") or usage
                for choice in chunk.get("choices") or []:
                    finish_reason = choice.get("finish_reason") or finish_reason
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        first = first or time.perf_counter()
                        parts.append(text)
                        if on_text:
                            on_text(text)

        last = time.perf_counter()
        reply = "".join(parts).strip()
        if not reply:
            raise ModelError("malformed", f"no text (finish_reason={finish_reason})")
        return ModelResponse(
            text=reply,
            usage=_usage(usage),
            timing=ModelTiming(
                ttft_ms=_ms(started, first),
                generation_ms=_ms(first, last),
                total_ms=_ms(started, last) or 0.0,
            ),
            reported_model=reported_model,
            finish_reason=finish_reason,
        )

    async def aclose(self) -> None:
        await self._client.aclose()


def _parse_chunk(data: str) -> dict[str, Any]:
    try:
        chunk = json.loads(data)
    except json.JSONDecodeError as decode_error:
        raise ModelError("malformed", f"unreadable stream chunk: {data[:80]!r}") from decode_error
    if not isinstance(chunk, dict):
        raise ModelError("malformed", "stream chunk is not an object")
    if "error" in chunk:
        error = chunk["error"] if isinstance(chunk["error"], dict) else {}
        code = error.get("code")
        kind = error_kind_for_status(code) if isinstance(code, int) else "unavailable"
        raise ModelError(kind, str(error.get("message") or chunk["error"])[:_ERROR_DETAIL_CHARS])
    return chunk


def _usage(raw: dict[str, Any] | None) -> Usage | None:
    if not raw or raw.get("prompt_tokens") is None or raw.get("completion_tokens") is None:
        return None
    cached = (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return Usage(
        input_tokens=raw["prompt_tokens"],
        output_tokens=raw["completion_tokens"],
        cached_input_tokens=cached,
    )


def _ms(start: float | None, end: float | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start) * 1000, 1)
