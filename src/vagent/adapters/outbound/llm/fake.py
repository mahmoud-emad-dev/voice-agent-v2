"""Deterministic text model for tests, local development and CI: no network, no cost.

It is a real TextModelPort implementation, not a mock: the turn service cannot tell it
from a provider adapter, which keeps the port honest.

Without a script it echoes the last message. With a script it plays one turn's steps in
order: a list of tool calls (sent to the turn's tools, as a provider's tool round) or the
final reply text. Each `generate` call plays the next script, so a test can script several
turns.
"""

import time
from collections.abc import Sequence

from vagent.application.ports import (
    ModelError,
    ModelErrorKind,
    ModelResponse,
    TextSink,
    ToolCall,
    ToolHandler,
    ToolReply,
)
from vagent.domain.turns import Message, ModelInfo, ModelTiming, Usage

Step = list[ToolCall] | str


class FakeTextModel:
    def __init__(
        self,
        *,
        fail_with: ModelErrorKind | None = None,
        scripts: Sequence[Sequence[Step]] = (),
    ) -> None:
        self.info = ModelInfo(route="fake", protocol="fake", model_id="fake-echo")
        self.calls: list[tuple[str, list[Message]]] = []
        self.tool_replies: list[list[ToolReply]] = []  # what the tools answered, per round
        self._fail_with = fail_with
        self._scripts = [list(script) for script in scripts]

    async def generate(
        self,
        system: str,
        messages: Sequence[Message],
        *,
        tools: ToolHandler | None = None,
        on_text: TextSink | None = None,
    ) -> ModelResponse:
        started = time.perf_counter()
        self.calls.append((system, list(messages)))
        if self._fail_with is not None:
            raise ModelError(self._fail_with, "fake failure")
        steps: list[Step] = self._scripts.pop(0) if self._scripts else []
        text = f"[fake] {messages[-1].content}"
        rounds = 0
        for step in steps:
            if isinstance(step, str):
                text = step
                break
            if tools is None:
                raise ModelError("rejected", "scripted tool call without tools")
            rounds += 1
            self.tool_replies.append(list(await tools(step)))
        if on_text:
            for word in text.split(" "):
                on_text(word + " ")
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        # About four characters per token: enough to exercise usage and cost plumbing.
        input_chars = len(system) + sum(len(m.content) for m in messages)
        return ModelResponse(
            text=text,
            usage=Usage(input_tokens=input_chars // 4, output_tokens=len(text) // 4 + 1),
            timing=ModelTiming(ttft_ms=elapsed, generation_ms=0.0, total_ms=elapsed),
            reported_model="fake-echo",
            finish_reason="stop",
            model_calls=rounds + 1,
        )

    async def aclose(self) -> None:
        return None
