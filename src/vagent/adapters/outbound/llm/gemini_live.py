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
  `generationComplete`. Usage comes with `turnComplete`, which follows 3-7 s later while
  the server waits for playback time. The reply is returned at `generationComplete`; the
  socket stays open in the background for at most `usage_wait_s` to collect the usage
  (`ModelResponse.late_usage`), so the visitor never waits for billing data.
- Tools are declared in the setup with `behavior: BLOCKING`, so the model waits for the
  result and answers in the same turn (probed on 3.8 and 4 Live: the call comes ~0.3 s
  after the message). A `toolCall` message is answered with `toolResponse` on the same
  socket. The tool set cannot change mid-session, so past the round limit the handler's
  limit replies are the only brake.
- Errors arrive as WebSocket close codes: 1007 invalid request, 1008 policy or auth,
  1011 internal error or quota ("exceeded your current quota").
- Spare session (`spare_session_s`, off by default): connect + setup take about 0.4 s of a
  ~1 s time to first text. After a turn, one session is set up again with
  the same setup and kept idle for that long; the next turn with the same setup (same
  site prompt and tools) takes it. Measured: an idle session survives 70 s; no tokens are
  reported until a message is sent; Live reported no cached input tokens, even within one
  session, so the spare saves time, not tokens.
"""

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.ports import (
    ModelError,
    ModelErrorKind,
    ModelResponse,
    TextSink,
    ToolCall,
    ToolDeclaration,
    ToolHandler,
)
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
        usage_wait_s: float = 12.0,
        max_reply_s: float = 60.0,
        spare_session_s: float = 0.0,
    ) -> None:
        self.info = ModelInfo(route=route, protocol="gemini_live", model_id=model_id, lane="live")
        self._url = url
        # The key goes only into this header; it is never logged or returned.
        self._headers = {"x-goog-api-key": api_key}
        self._max_output_tokens = max_output_tokens
        self._timeout_s = timeout_s
        self._usage_wait_s = usage_wait_s
        self._max_reply_s = max(max_reply_s, timeout_s)  # the hard total, whatever arrives
        self._spare_s = spare_session_s
        # (setup text, session, monotonic expiry): at most one, taken by the next turn.
        self._spare: tuple[str, ClientConnection, float] | None = None
        self._spare_task: asyncio.Task[None] | None = None
        self.spare_used = 0  # turns that skipped connect + setup (for measurements)

    async def aclose(self) -> None:
        if self._spare_task is not None:
            self._spare_task.cancel()
        await self._drop_spare()

    async def _drop_spare(self) -> None:
        spare, self._spare = self._spare, None
        if spare is not None:
            await _close(spare[1])

    async def _session(self, setup: str) -> ClientConnection:
        """The spare session when it fits this turn, else a new one, set up."""
        spare, self._spare = self._spare, None
        if spare is not None:
            key, session, expires = spare
            if self._spare_task is not None:
                self._spare_task.cancel()  # its expiry no longer applies
            if key == setup and time.monotonic() < expires and session.state.name == "OPEN":
                self.spare_used += 1
                return session
            await _close(session)
        return await self._new_session(setup)

    async def _new_session(self, setup: str) -> ClientConnection:
        session = await connect(
            self._url,
            additional_headers=self._headers,
            open_timeout=self._timeout_s,
            max_size=None,  # audio frames can exceed the 1 MiB default
        )
        try:
            await session.send(setup)
            if "setupComplete" not in decode(await session.recv()):
                raise ModelError("malformed", "the session did not confirm the setup")
        except BaseException:
            await _close(session)
            raise
        return session

    def _prepare_spare(self, setup: str) -> None:
        if self._spare_s <= 0 or (self._spare_task is not None and not self._spare_task.done()):
            return

        async def prepare() -> None:
            try:
                session = await self._new_session(setup)
            except Exception:  # a spare is only a head start: the next turn opens its own
                return
            await self._drop_spare()
            self._spare = (setup, session, time.monotonic() + self._spare_s)
            await asyncio.sleep(self._spare_s)
            if self._spare is not None and self._spare[1] is session:
                await self._drop_spare()  # unused: let it go

        self._spare_task = asyncio.create_task(prepare())

    async def generate(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: ToolHandler | None = None,
        on_text: TextSink | None = None,
    ) -> ModelResponse:
        model_id = self.info.model_id
        started = time.perf_counter()
        session: ClientConnection | None = None
        try:
            # The bound is on silence, not on the whole reply: a Live model writes about as
            # fast as it would speak, so a long spoken reply outlasts any fixed total while
            # it is still arriving (and the cascade is already speaking it). Each piece of
            # text gives it another `timeout_s`, within a hard total of `max_reply_s`.
            async with (
                asyncio.timeout(self._max_reply_s),
                asyncio.timeout(self._timeout_s) as deadline,
            ):

                def progress(delta: str) -> None:
                    deadline.reschedule(asyncio.get_running_loop().time() + self._timeout_s)
                    if on_text is not None:
                        on_text(delta)

                setup = self._setup(model_id, system, tools)
                session = await self._session(setup)
                connected = time.perf_counter()
                await session.send(json.dumps(_client_content(messages), ensure_ascii=False))
                response = await self._read_reply(
                    session, model_id, started, connected, tools, progress
                )
        except TimeoutError as error:
            await _close(session)
            raise ModelError(
                "timeout", f"no new text in {self._timeout_s}s or over {self._max_reply_s}s"
            ) from error
        except ConnectionClosed as error:
            code = error.rcvd.code if error.rcvd else None
            reason = error.rcvd.reason if error.rcvd else ""
            raise ModelError(
                kind_for_close(code, reason), f"closed {code}: {reason[:200]}"
            ) from error
        except InvalidStatus as error:
            status = error.response.status_code
            raise ModelError(
                error_kind_for_status(status), f"handshake {status}", status=status
            ) from error
        except (InvalidHandshake, OSError) as error:
            await _close(session)
            raise ModelError("unavailable", type(error).__name__) from error
        except BaseException:
            await _close(session)
            raise
        self._prepare_spare(setup)
        if response.usage is not None:
            await _close(session)
            return response
        # The socket now belongs to the background usage reader, which closes it.
        late = asyncio.ensure_future(self._late_usage(session))
        return replace(response, late_usage=late)

    def _setup(self, model_id: str, system: str, tools: ToolHandler | None) -> str:
        setup: dict[str, Any] = {
            "model": f"models/{model_id}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "maxOutputTokens": self._max_output_tokens,
            },
            "systemInstruction": {"parts": [{"text": system}]},
            "outputAudioTranscription": {},
        }
        if tools is not None:
            setup["tools"] = [
                {"functionDeclarations": [function_declaration(d) for d in tools.declarations]}
            ]
        return json.dumps({"setup": setup}, ensure_ascii=False)

    async def _read_reply(
        self,
        session: ClientConnection,
        model_id: str,
        started: float,
        connected: float,
        tools: ToolHandler | None,
        on_text: TextSink | None,
    ) -> ModelResponse:
        """Read until the reply is complete; usage is kept only if it came with it."""
        parts: list[str] = []
        first: float | None = None
        usage: dict[str, Any] | None = None
        rounds = 0
        waiting = False  # tool results sent, the answer not started yet
        while True:
            message = decode(await session.recv())
            if "toolCall" in message:
                if tools is None:
                    raise ModelError("malformed", "tool call in a session without tools")
                calls = [
                    ToolCall(
                        c.get("id") or f"call_{rounds}_{i}", c.get("name", ""), c.get("args") or {}
                    )
                    for i, c in enumerate(message["toolCall"].get("functionCalls") or [])
                ]
                replies = await tools(calls)
                rounds, waiting = rounds + 1, True
                responses = [
                    {"id": r.call_id, "name": r.name, "response": dict(r.content)} for r in replies
                ]
                await session.send(
                    json.dumps(
                        {"toolResponse": {"functionResponses": responses}}, ensure_ascii=False
                    )
                )
                continue
            content = message.get("serverContent") or {}
            text = (content.get("outputTranscription") or {}).get("text")
            if text:
                first = first or time.perf_counter()
                parts.append(text)
                if on_text:
                    on_text(text)
                waiting = False
            usage = message.get("usageMetadata") or usage
            done = any(
                content.get(k) for k in ("generationComplete", "interrupted", "turnComplete")
            )
            # A turn can close right after a call (non-blocking behaviour); the answer
            # then comes in a new generation, so keep reading.
            if done and not waiting:
                break
        complete = time.perf_counter()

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
            model_calls=rounds + 1,
        )

    async def _late_usage(self, session: ClientConnection) -> Usage | None:
        """Wait (bounded) for the usage that comes with turnComplete; never raises."""
        try:
            async with asyncio.timeout(self._usage_wait_s):
                while True:
                    message = decode(await session.recv())
                    if message.get("usageMetadata"):
                        return _usage(message["usageMetadata"])
                    if (message.get("serverContent") or {}).get("turnComplete"):
                        return None
        except TimeoutError, ConnectionClosed, ModelError:
            return None
        finally:
            await _close(session)


async def _close(session: ClientConnection | None) -> None:
    if session is not None:
        await session.close()


def function_declaration(
    declaration: ToolDeclaration, behavior: str = "BLOCKING"
) -> dict[str, Any]:
    # BLOCKING: the model waits for our response and answers in the same turn. Without
    # it (non-blocking default) the turn ends at the call and a second generation follows.
    return {
        "name": declaration.name,
        "description": declaration.description,
        "parameters": _gemini_schema(declaration.parameters),
        "behavior": behavior,
    }


def _gemini_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """JSON Schema types in the API's upper-case enum (OBJECT, STRING...), recursively."""
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "type":
            out[key] = str(value).upper()
        elif key == "properties":
            out[key] = {name: _gemini_schema(prop) for name, prop in value.items()}
        else:
            out[key] = value
    return out


def _client_content(messages: Sequence[Message]) -> dict[str, Any]:
    turns = [
        {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
        for m in messages
    ]
    return {"clientContent": {"turns": turns, "turnComplete": True}}


def decode(raw: str | bytes) -> dict[str, Any]:
    try:
        message = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ModelError("malformed", "unreadable Live message") from error
    if not isinstance(message, dict):
        raise ModelError("malformed", "Live message is not an object")
    return message


def kind_for_close(code: int | None, reason: str) -> ModelErrorKind:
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
