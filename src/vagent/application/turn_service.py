"""TurnService: the one place a text turn is executed.

request -> site -> context sections (policy, site profile, recent turns, user input)
-> assembled context -> model -> result, ledger record with the context composition, log.
Cascade voice will call this service directly; realtime voice gets its own coordinator but
shares the same domain contracts, context rules and measurement records.
"""

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

import structlog

from vagent.application.context import (
    TOKEN_ESTIMATE_METHOD,
    AssembledContext,
    ContextBudget,
    ContextSection,
    assemble,
)
from vagent.application.ports import ModelError, ModelResponse, TextModelPort
from vagent.application.prompts import PromptRegistry
from vagent.domain.sites import Site
from vagent.domain.turns import TurnRequest, TurnResult, Usage
from vagent.observability.measurement import SectionRecord, TurnRecord

logger = structlog.stdlib.get_logger("vagent.turns")


class UnknownSite(Exception):
    def __init__(self, site_id: str) -> None:
        super().__init__(f"unknown site: {site_id}")
        self.site_id = site_id


@dataclass(frozen=True)
class ContextPolicy:
    """How a turn's context is built: the recent-message window and the token budgets.

    The version names the algorithm; the hash of the effective numbers is recorded with it,
    so a budget changed in settings is visible in the data without a code change.
    """

    version: str
    recent_max_messages: int
    budget: ContextBudget

    @property
    def id(self) -> str:
        numbers = json.dumps([self.recent_max_messages, asdict(self.budget)], sort_keys=True)
        return f"{self.version}#{hashlib.sha256(numbers.encode()).hexdigest()[:6]}"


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
        prompts: PromptRegistry,
        context: ContextPolicy,
        pricing: Pricing,
        record: Callable[[TurnRecord], None],
    ) -> None:
        self._model = model
        self._sites = sites
        self._prompts = prompts
        self._context = context
        self._pricing = pricing
        self._record = record

    async def handle(self, request: TurnRequest) -> TurnResult:
        site = self._sites.get(request.site_id)
        if site is None:
            raise UnknownSite(request.site_id)

        turn_id = uuid.uuid4().hex[:16]
        started = time.perf_counter()
        recent = request.history[-self._context.recent_max_messages :]
        if not self._context.recent_max_messages:
            recent = []
        sections = [
            ContextSection(
                "system_policy", "core", self._prompts.core.source, self._prompts.core.text
            ),
            ContextSection(
                "site_profile",
                "site",
                f"site:{site.site_id}|{self._prompts.site.source}",
                self._prompts.render_site(site),
            ),
            ContextSection("recent_turns", "recent", "request:history", messages=tuple(recent)),
            ContextSection("user_input", "message", "request:message", request.message),
        ]
        context = assemble(sections, self._context.budget)
        record = TurnRecord(
            at=datetime.now(UTC),
            turn_id=turn_id,
            request_id=structlog.contextvars.get_contextvars().get("request_id"),
            site_id=site.site_id,
            prompt_version=self._prompts.core.version,
            prompt_sha=self._prompts.prompt_sha(None),
            context_policy=self._context.id,
            route=self._model.info.route,
            protocol=self._model.info.protocol,
            lane=self._model.info.lane,
            model_id=self._model.info.model_id,
            history_received=len(request.history),
            recent_messages=len(context.messages) - 1,
            message_chars=len(request.message),
            **_context_fields(context),
        )

        with structlog.contextvars.bound_contextvars(turn_id=turn_id):
            try:
                response = await self._model.generate(context.system, context.messages)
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

            result = self._result(turn_id, response, record.recent_messages)
            self._record(_completed(record, response, result, _ms_since(started)))
            logger.info(
                "turn completed",
                route=result.model.route,
                model_id=result.model.model_id,
                context_tokens=context.estimated_tokens,
                ttft_ms=result.timing.ttft_ms,
                total_ms=result.timing.total_ms,
                output_tokens=result.usage.output_tokens if result.usage else None,
            )
        return result

    def _result(self, turn_id: str, response: ModelResponse, recent_messages: int) -> TurnResult:
        info = self._model.info.model_copy(update={"reported_model": response.reported_model})
        return TurnResult(
            turn_id=turn_id,
            reply=response.text,
            model=info,
            prompt_version=self._prompts.core.version,
            history_used=recent_messages,
            usage=response.usage,
            cost_usd=self._pricing.cost_usd(response.usage) if response.usage else None,
            timing=response.timing,
        )


def _context_fields(context: AssembledContext) -> dict[str, object]:
    return {
        "token_estimate_method": TOKEN_ESTIMATE_METHOD,
        "estimated_input_tokens": context.estimated_tokens,
        "static_tokens": context.tokens_by_stability["static"],
        "session_tokens": context.tokens_by_stability["per_session"],
        "turn_tokens": context.tokens_by_stability["per_turn"],
        "sections": [SectionRecord(**asdict(section)) for section in context.sections],
    }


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
