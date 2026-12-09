"""ToolRunner: the one path from a model's tool call to a verified result.

model tool call -> parse -> known tool? -> site can serve it? -> Pydantic validation ->
duplicate? -> handler (with timeout) -> compact result for the model + execution record.

Every channel uses it: text turns now, the Live voice session later (the same calls arrive
on its socket). Each failure becomes a bounded, model-readable error object and a traced
status, never an exception that ends the turn; only a model that keeps calling tools past
the round limit ends it (ToolLoopLimit).

Statuses, kept apart so evaluation can count them separately:
- unknown_tool, invalid_args (structure: JSON, unknown field, type, enum, missing field);
- unavailable (the site lacks the data the tool needs);
- not_found (an entity id the shop does not know), rejected (the service refused the
  request as asked: unknown category or brand, bad price range...);
- timeout, error (unexpected; the model sees no internals);
- duplicate (the same call again in this turn: the earlier result is returned, not re-run);
- loop_limit (a round past `max_rounds`: the model is told to answer with what it has).
"""

import asyncio
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

import structlog
from pydantic import ValidationError

from vagent.application.context import estimate_tokens
from vagent.application.ports import ToolCall, ToolDeclaration, ToolReply
from vagent.application.services.catalog import CatalogError
from vagent.application.tools.spec import SiteData, ToolContext, ToolRegistry
from vagent.domain.events import DomainEvent

logger = structlog.stdlib.get_logger("vagent.tools")

ToolStatus = Literal[
    "ok",
    "unknown_tool",
    "invalid_args",
    "unavailable",
    "not_found",
    "rejected",
    "timeout",
    "error",
    "duplicate",
    "loop_limit",
]
_SITE_DATA: tuple[SiteData, ...] = get_args(SiteData)
_MAX_ERRORS = 4  # validation errors shown to the model per call


_Executed = tuple[
    ToolStatus,
    dict[str, Any] | None,
    dict[str, Any],
    tuple[DomainEvent, ...],
    dict[str, Any] | None,
]


class ToolLoopLimit(Exception):
    """The model kept calling tools after it was told the limit was reached."""


@dataclass(frozen=True)
class ToolExecution:
    """One call, as traced: what was asked, what was validated, what came back."""

    round: int
    call_id: str
    name: str
    status: ToolStatus
    args: dict[str, Any] | None  # validated arguments (None if validation failed)
    error: str | None  # short reason for any status but ok
    ms: float
    result_tokens: int
    started: float  # perf_counter, for the turn's latency breakdown
    events: tuple[DomainEvent, ...] = ()  # verified facts of an ok call
    trace: dict[str, Any] | None = None  # the handler's own trace (retrieval), record only
    # What the model was given (ok calls only). In memory for the turn; never recorded.
    result: dict[str, Any] | None = field(default=None, repr=False)


@dataclass
class TurnTools:
    """The tools of one turn: implements the model port's ToolHandler."""

    registry: ToolRegistry
    context: ToolContext
    max_rounds: int
    declarations: Sequence[ToolDeclaration]
    # A call may take this long even where its tool allows less: delegated work, whose visitor
    # is not kept in silence, can wait for a slow shop.
    patience_s: float = 0.0
    executions: list[ToolExecution] = field(default_factory=list)
    rounds: int = 0
    # perf_counter start and end of each round: when the model's calls arrived and when
    # the replies were ready to go back.
    spans: list[tuple[float, float]] = field(default_factory=list)
    # Observers: told when a call starts and when it has run (with its verified events), so
    # the page and the visitor's screen can follow the turn while it is still running.
    on_started: list[Callable[[ToolCall], object]] = field(default_factory=list)
    on_finished: list[Callable[[ToolExecution], object]] = field(default_factory=list)
    _done: dict[str, dict[str, Any]] = field(default_factory=dict)  # call key -> reply

    @property
    def exhausted(self) -> bool:
        return self.rounds >= self.max_rounds

    async def __call__(self, calls: Sequence[ToolCall]) -> Sequence[ToolReply]:
        self.rounds += 1
        if self.rounds > self.max_rounds + 1:
            raise ToolLoopLimit(f"tool calls after {self.max_rounds} rounds and a limit reply")
        started = time.perf_counter()
        replies = [ToolReply(c.id, c.name, await self._one(c)) for c in calls]
        self.spans.append((started, time.perf_counter()))
        return replies

    async def _one(self, call: ToolCall) -> dict[str, Any]:
        for listener in self.on_started:
            listener(call)
        started = time.perf_counter()
        status, args, content, events, trace = await self._execute(call)
        error = None if status == "ok" else str(content.get("hint") or content.get("error"))
        tokens = estimate_tokens(json.dumps(content, ensure_ascii=False))
        execution = ToolExecution(
            round=self.rounds,
            call_id=call.id,
            name=call.name,
            status=status,
            args=args,
            error=error[:200] if error else None,
            ms=round((time.perf_counter() - started) * 1000, 2),
            result_tokens=tokens,
            started=started,
            events=events,
            trace=trace,
            result=content if status == "ok" else None,
        )
        self.executions.append(execution)
        for observer in self.on_finished:
            observer(execution)
        if status not in ("ok", "duplicate"):
            logger.info("tool call failed", tool=call.name, status=status, error=error)
        return content

    @property
    def events(self) -> list[DomainEvent]:
        return [event for e in self.executions for event in e.events]

    async def _execute(self, call: ToolCall) -> _Executed:
        if self.rounds > self.max_rounds:
            hint = "tool limit for this message reached: answer now with what you have"
            return "loop_limit", None, _error("tool_limit", hint), (), None
        spec = self.registry.get(call.name)
        if spec is None or call.name not in {d.name for d in self.declarations}:
            return (
                "unknown_tool",
                None,
                _error("unknown_tool", "use only the tools offered"),
                (),
                None,
            )
        missing = [d for d in spec.requires if not self.context.has(d)]
        if missing:
            return (
                "unavailable",
                None,
                _error("unavailable", "this shop has no such data"),
                (),
                None,
            )
        try:
            raw = _arguments(call.arguments)
            args = spec.args.model_validate(raw)
        except (ValueError, ValidationError) as invalid:
            return "invalid_args", None, _error("invalid_arguments", _describe(invalid)), (), None
        validated = args.model_dump(exclude_none=True)
        key = f"{spec.name}:{json.dumps(validated, sort_keys=True, ensure_ascii=False)}"
        if call.id in self._done or key in self._done:
            earlier = self._done.get(call.id) or self._done[key]
            note = {"note": "same call as earlier in this message; this is its result"}
            return "duplicate", validated, earlier | note, (), None
        try:
            async with asyncio.timeout(
                max(spec.limit_s(self.context.commerce is not None), self.patience_s)
            ):
                output = await spec.handler(args, self.context)
        except TimeoutError:
            return (
                "timeout",
                validated,
                _error("timeout", "the shop did not answer in time"),
                (),
                None,
            )
        except CatalogError as refused:
            status: ToolStatus = "not_found" if refused.code == "unknown_product" else "rejected"
            return status, validated, _error(refused.code, refused.hint), (), None
        except Exception:
            logger.exception("tool handler failed", tool=spec.name)
            return (
                "error",
                validated,
                _error("internal_error", "the tool failed; do not retry"),
                (),
                None,
            )
        content = output.result.model_dump(mode="json", exclude_none=True)
        self._done[call.id] = self._done[key] = content
        return "ok", validated, content, output.events, output.trace


class ToolRunner:
    """Built once per process; `for_turn` gives the per-turn handler."""

    def __init__(self, registry: ToolRegistry, *, max_rounds: int) -> None:
        self.registry = registry
        self.max_rounds = max_rounds

    def for_turn(
        self,
        context: ToolContext,
        vocab: Mapping[str, Sequence[str]],
        allowed: frozenset[str] | None = None,
        max_rounds: int | None = None,
        patience_s: float = 0.0,
    ) -> TurnTools:
        """`allowed`: a role's tool subset (None: every tool the site can serve). A call to a
        tool outside it is refused as unknown_tool, like any tool not offered."""
        available = {data for data in _SITE_DATA if context.has(data)}
        declarations = self.registry.declarations(available, vocab)
        if allowed is not None:
            declarations = [d for d in declarations if d.name in allowed]
        return TurnTools(
            registry=self.registry,
            context=context,
            max_rounds=max_rounds or self.max_rounds,
            declarations=declarations,
            patience_s=patience_s,
        )


def _arguments(raw: Mapping[str, Any] | str) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as error:
            raise ValueError("arguments are not valid JSON") from error
    return dict(raw)


def _describe(invalid: Exception) -> str:
    if not isinstance(invalid, ValidationError):
        return str(invalid)
    parts = [
        f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
        for e in invalid.errors()[:_MAX_ERRORS]
    ]
    return "; ".join(parts)


def _error(code: str, hint: str) -> dict[str, Any]:
    return {"error": code, "hint": hint}
