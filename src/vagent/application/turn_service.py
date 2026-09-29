"""TurnService: the one place a text turn is executed.

request -> site -> versioned prompt + bounded history -> model -> result, ledger record, log.
Cascade voice will call this service directly; realtime voice gets its own coordinator but
shares the same domain contracts and measurement records.
"""

import hashlib
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from string import Template

import structlog

from vagent.application.ports import ModelError, ModelResponse, TextModelPort
from vagent.domain.sites import Site
from vagent.domain.turns import Message, TurnRequest, TurnResult, Usage
from vagent.observability.measurement import TurnRecord

logger = structlog.stdlib.get_logger("vagent.turns")


class UnknownSite(Exception):
    def __init__(self, site_id: str) -> None:
        super().__init__(f"unknown site: {site_id}")
        self.site_id = site_id


@dataclass(frozen=True)
class Prompt:
    """A system prompt file. The version is its file name; the hash catches silent edits."""

    version: str
    sha: str
    template: Template

    @classmethod
    def load(cls, prompt_dir: Path, version: str) -> Prompt:
        text = (prompt_dir / f"{version}.md").read_text(encoding="utf-8")
        sha = hashlib.sha256(text.encode()).hexdigest()[:12]
        return cls(version=version, sha=sha, template=Template(text))

    def render(self, site: Site) -> str:
        # substitute (not safe_substitute): a missing placeholder is a bug, not a blank.
        return self.template.substitute(site_name=site.name, site_kind=site.kind)


@dataclass(frozen=True)
class HistoryPolicy:
    max_messages: int
    max_chars: int

    def apply(self, history: Sequence[Message]) -> list[Message]:
        """Keep the most recent messages within both limits, starting with a user message.

        Every resent token costs money and latency on every turn, so the window is bounded
        even though the client holds the full history.
        """
        kept = list(history[-self.max_messages :]) if self.max_messages else []
        while kept and sum(len(m.content) for m in kept) > self.max_chars:
            kept.pop(0)
        # Some providers reject a conversation that opens with the assistant.
        while kept and kept[0].role == "assistant":
            kept.pop(0)
        return kept


@dataclass(frozen=True)
class Pricing:
    """List price in USD per million tokens."""

    input_per_m: float
    output_per_m: float
    cached_input_per_m: float | None = None  # None: cached tokens billed as normal input

    def cost_usd(self, usage: Usage) -> float:
        cached_price = self.cached_input_per_m
        if cached_price is None:
            cached_price = self.input_per_m
        uncached = usage.input_tokens - usage.cached_input_tokens
        total = (
            uncached * self.input_per_m
            + usage.cached_input_tokens * cached_price
            + usage.output_tokens * self.output_per_m
        )
        return round(total / 1_000_000, 8)


class TurnService:
    def __init__(
        self,
        model: TextModelPort,
        *,
        sites: Mapping[str, Site],
        prompt: Prompt,
        history: HistoryPolicy,
        pricing: Pricing,
        record: Callable[[TurnRecord], None],
    ) -> None:
        self._model = model
        self._sites = sites
        self._prompt = prompt
        self._history = history
        self._pricing = pricing
        self._record = record

    async def handle(self, request: TurnRequest) -> TurnResult:
        site = self._sites.get(request.site_id)
        if site is None:
            raise UnknownSite(request.site_id)

        turn_id = uuid.uuid4().hex[:16]
        started = time.perf_counter()
        history = self._history.apply(request.history)
        messages = [*history, Message(role="user", content=request.message)]
        record = TurnRecord(
            at=datetime.now(UTC),
            turn_id=turn_id,
            request_id=structlog.contextvars.get_contextvars().get("request_id"),
            site_id=site.site_id,
            prompt_version=self._prompt.version,
            prompt_sha=self._prompt.sha,
            route=self._model.info.route,
            protocol=self._model.info.protocol,
            lane=self._model.info.lane,
            model_id=self._model.info.model_id,
            history_received=len(request.history),
            history_used=len(history),
            history_chars=sum(len(m.content) for m in history),
            message_chars=len(request.message),
        )

        with structlog.contextvars.bound_contextvars(turn_id=turn_id):
            try:
                response = await self._model.generate(self._prompt.render(site), messages)
            except ModelError as error:
                # Failed calls are measured too: the error rate is a metric, not noise.
                failed = record.model_copy(
                    update={
                        "outcome": "error",
                        "error_kind": error.kind,
                        "turn_ms": _ms_since(started),
                    }
                )
                self._record(failed)
                logger.warning("turn failed", error_kind=error.kind, status=error.status)
                raise

            result = self._result(turn_id, response, len(history))
            self._record(_completed(record, response, result, _ms_since(started)))
            logger.info(
                "turn completed",
                route=result.model.route,
                model_id=result.model.model_id,
                ttft_ms=result.timing.ttft_ms,
                total_ms=result.timing.total_ms,
                output_tokens=result.usage.output_tokens if result.usage else None,
            )
        return result

    def _result(self, turn_id: str, response: ModelResponse, history_used: int) -> TurnResult:
        info = self._model.info.model_copy(update={"reported_model": response.reported_model})
        return TurnResult(
            turn_id=turn_id,
            reply=response.text,
            model=info,
            prompt_version=self._prompt.version,
            history_used=history_used,
            usage=response.usage,
            cost_usd=self._pricing.cost_usd(response.usage) if response.usage else None,
            timing=response.timing,
        )


def _completed(
    record: TurnRecord, response: ModelResponse, result: TurnResult, turn_ms: float
) -> TurnRecord:
    usage = response.usage
    return record.model_copy(
        update={
            "outcome": "ok",
            "reported_model": response.reported_model,
            "finish_reason": response.finish_reason,
            "input_tokens": usage.input_tokens if usage else None,
            "output_tokens": usage.output_tokens if usage else None,
            "cached_input_tokens": usage.cached_input_tokens if usage else None,
            "cost_usd": result.cost_usd,
            "ttft_ms": response.timing.ttft_ms,
            "generation_ms": response.timing.generation_ms,
            "model_ms": response.timing.total_ms,
            "connect_ms": response.timing.connect_ms,
            "turn_ms": turn_ms,
            "reply_chars": len(response.text),
        }
    )


def _ms_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
