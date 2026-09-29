"""Deterministic text model for tests, local development and CI: no network, no cost.

It is a real TextModelPort implementation, not a mock: the turn service cannot tell it
from a provider adapter, which keeps the port honest.
"""

import time
from collections.abc import Sequence

from vagent.application.ports import ModelError, ModelErrorKind, ModelResponse
from vagent.domain.turns import Message, ModelInfo, ModelTiming, Usage


class FakeTextModel:
    def __init__(self, *, fail_with: ModelErrorKind | None = None) -> None:
        self.info = ModelInfo(route="fake", protocol="fake", model_id="fake-echo")
        self.calls: list[tuple[str, list[Message]]] = []
        self._fail_with = fail_with

    async def generate(self, system: str, messages: Sequence[Message]) -> ModelResponse:
        started = time.perf_counter()
        self.calls.append((system, list(messages)))
        if self._fail_with is not None:
            raise ModelError(self._fail_with, "fake failure")
        text = f"[fake] {messages[-1].content}"
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        # About four characters per token: enough to exercise usage and cost plumbing.
        input_chars = len(system) + sum(len(m.content) for m in messages)
        return ModelResponse(
            text=text,
            usage=Usage(input_tokens=input_chars // 4, output_tokens=len(text) // 4 + 1),
            timing=ModelTiming(ttft_ms=elapsed, generation_ms=0.0, total_ms=elapsed),
            reported_model="fake-echo",
            finish_reason="stop",
        )

    async def aclose(self) -> None:
        return None
