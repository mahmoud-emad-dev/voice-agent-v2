"""Delegations: the coordinator of one voice connection's delegated work.

front's `delegate` call -> DelegationRequest (the application fills in who and where)
-> ExecutionPolicy -> a role or specialist turn (TurnService.delegated: the shared context,
tools, workflows and authority) -> checked -> maybe once more on the stronger model
-> DelegatedResult for the front to speak.

Identity and staleness. Every request has an id and a generation. A request from a later
visitor turn replaces the earlier ones, unless the front says both are still wanted; so do
the visitor's own words when they call it off or plainly turn to another subject. A replaced
job is cancelled; whatever it still returns is stale: not spoken, its page commands not sent.

Repeats. A voice model sometimes asks for the same kind of work again by itself, often right
after its own "one moment". The worker was given everything the visitor had said, so without
a new word from them a second run has nothing new to find: it is not run, and the call is
answered from the first one (Repeat).

Cancelling. Stopping a job stops its model and tool calls. It undoes nothing: the only
effects in this system follow a visitor's click on a card, outside any delegated job, so a
click already made stands and a proposal already prepared waits for its click or expires.
"""

import asyncio
import contextlib
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, get_args

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vagent.application.execution import CAPABILITY_ROLES, Decision
from vagent.application.grounding import amount_in_words, unsupported_numbers
from vagent.application.ports import ModelError, StateUnavailable, ToolDeclaration, UnknownSession
from vagent.application.retrieval.text import normalize
from vagent.application.routing import adds_on, by_rules, called_off
from vagent.application.tools.runner import ToolExecution, ToolLoopLimit
from vagent.application.tools.spec import flat_schema
from vagent.application.turn_service import DelegatedTurn, TurnService, VoiceStart
from vagent.domain.delegation import (
    MAX_TASK_CHARS,
    Capability,
    DelegatedResult,
    DelegationRequest,
    DelegationStatus,
    Fact,
    NextAction,
)
from vagent.domain.events import CartLineProposed, ReturnProposed
from vagent.domain.roles import RoleName
from vagent.domain.ui_commands import UICommand
from vagent.observability.measurement import DelegationAttempt, DelegationRecord

logger = structlog.stdlib.get_logger("vagent.delegation")

TOOL_NAME = "delegate"
# Jobs running at once on one connection: a visitor rarely asks for more than two things.
MAX_RUNNING = 3
# The first attempt's share of the deadline when a stronger second one is possible.
FIRST_ATTEMPT_SHARE = 0.6
# A tool that ended in one of these gave no answer. not_found and rejected are answers.
_NO_ANSWER = frozenset(
    {"timeout", "error", "invalid_args", "unknown_tool", "unavailable", "loop_limit"}
)
# Of those, our side broke: what the model says next rests on nothing (after invalid
# arguments it may rightly ask the visitor for what is missing).
_BROKE = frozenset({"timeout", "error", "unavailable"})

# The visitor says something about the product's state. The shop's yes to a return covers only
# the order and the dates, so the two together need the policy read with care.
_CONDITION = re.compile(
    r"\b(?:opened|unsealed|used|worn|tried|seal|scratch\w*|missing)\b"
    r"|فتحت|مفتوح|استخدمت|استعملت|مستخدم|مستعمل|جربت|لبست|الختم|مخدوش|ناقص"
)


class DelegateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: str = Field(
        json_schema_extra={"vocab": "capability"},
        description=(
            "products: finding, comparing, prices, stock, the cart, offering a line. "
            "policies: delivery, payment, warranty, general rules. orders: the visitor's own "
            "order. returns: returning something, or whether they can. help: the site's help "
            "pages. other: anything else that needs a fact."
        ),
    )
    request: str = Field(
        min_length=1,
        max_length=MAX_TASK_CHARS,
        description=(
            "What the visitor wants, complete on its own, in their language, with every "
            "detail they gave (names, numbers, budget, order details) exactly as said."
        ),
    )
    keep_earlier: bool = Field(
        default=False,
        description="True only when they still want the answer to the request before this one.",
    )


def declaration(capabilities: tuple[Capability, ...]) -> ToolDeclaration:
    return ToolDeclaration(
        TOOL_NAME,
        "Ask the shop's systems to find something out or prepare something for the visitor. "
        "It returns verified facts and the answer to give. It is the only source of shop "
        "facts for the kinds of work listed.",
        flat_schema(DelegateArgs, {"capability": capabilities}),
        blocking=False,
    )


@dataclass
class Job:
    request: DelegationRequest
    asked_at: float
    # Why the visitor no longer waits for it; None while they do.
    dropped: str | None = None
    dropped_at: float | None = None
    decision: Decision | None = None
    attempts: list[DelegationAttempt] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    task: asyncio.Task[DelegatedResult] | None = None
    finished_at: float | None = None
    filler_at: float | None = None
    recorded: bool = False
    result: DelegatedResult | None = None
    followed: bool = False  # the visitor has said something since the turn that asked for it

    @property
    def current(self) -> bool:
        return self.dropped is None

    @property
    def running(self) -> bool:
        return self.finished_at is None


@dataclass(frozen=True)
class Repeat:
    """The front asked again for work the visitor has added nothing to: `of` answers it."""

    of: Job


class Delegations:
    def __init__(
        self,
        service: TurnService,
        start: VoiceStart,
        connection_id: str,
        record: Callable[[Any], None],
    ) -> None:
        self._service = service
        self._start = start
        self._connection_id = connection_id
        self._record = record
        self._policy = service.execution
        self._generation = 0
        self._failed: set[Capability] = set()  # kinds of work whose last job failed
        self.jobs: list[Job] = []
        self._latest: dict[Capability, Job] = {}  # the last job of each kind, finished or not

    def begin(
        self,
        arguments: Mapping[str, Any] | str,
        *,
        turn_id: str,
        words: str,
        shop_cart: str | None,
        on_ui: Callable[[list[UICommand]], None],
    ) -> Job | Repeat | DelegatedResult:
        """Start the work the front asked for; a result at once when it cannot start."""
        request_id = uuid.uuid4().hex[:16]
        try:
            args = (
                DelegateArgs.model_validate_json(arguments)
                if isinstance(arguments, str)
                else DelegateArgs.model_validate(dict(arguments))
            )
        except ValidationError:
            return _refusal(request_id, "invalid_arguments")
        kind = next((c for c in get_args(Capability) if c == args.capability), None)
        if kind is None or kind not in self._start.surface.delegated:
            return _refusal(request_id, "unavailable_capability")
        if (earlier := self._repeated(kind, args.request, turn_id)) is not None:
            return Repeat(earlier)
        if not args.keep_earlier:
            self._replace(turn_id)
        if sum(job.running and job.current for job in self.jobs) >= MAX_RUNNING:
            return _refusal(request_id, "too_many_requests")
        self._generation += 1
        request = DelegationRequest(
            request_id=request_id,
            trace_id=turn_id,
            connection_id=self._connection_id,
            scope=self._start.session.key.scope,
            session_id=self._start.session.session_id,
            generation=self._generation,
            capability=kind,
            task=args.request,
            visitor_words=words,
            deadline_s=self._policy.deadline_s,
        )
        job = Job(request, time.monotonic())
        self.jobs = [j for j in self.jobs if j.running] + [job]
        self._latest[kind] = job

        def show(commands: list[UICommand]) -> None:
            if job.current:
                on_ui(commands)

        job.task = asyncio.create_task(self._work(job, shop_cart, show))
        return job

    async def result(self, job: Job) -> DelegatedResult:
        """The job's result, whatever became of it."""
        assert job.task is not None
        try:
            result = await asyncio.shield(job.task)
        except asyncio.CancelledError:
            if not job.task.cancelled():
                raise  # the caller was cancelled, not the job
            result = self._outcome(job, "cancelled", (job.dropped or "cancelled",))
        job.finished_at = job.finished_at or time.monotonic()
        if not job.current and result.status != "cancelled":
            result = result.model_copy(update={"status": "stale"})
        elif job.current:
            unanswered = result.status in ("failed", "timeout")
            (self._failed.add if unanswered else self._failed.discard)(job.request.capability)
        job.result = result
        return result

    def heard(self, words: str, turn_id: str) -> None:
        """What the visitor said in a later turn, so far: it may end the wait by itself."""
        if words.strip():
            for job in self._latest.values():
                job.followed = job.followed or job.request.trace_id != turn_id
        waiting = [j for j in self.jobs if j.current and j.request.trace_id != turn_id]
        if not waiting:
            return
        off = called_off(words)
        decided = by_rules(words)
        adds_to_it = adds_on(words)
        for job in waiting:
            topic = CAPABILITY_ROLES.get(job.request.capability)
            if off:
                self.drop(job, "called_off")
            elif (
                not adds_to_it
                and decided is not None
                and decided[0] in ("sales", "support")
                and topic is not None
                and decided[0] != topic
            ):
                self.drop(job, "changed_subject")

    def _repeated(self, kind: Capability, task: str, turn_id: str) -> Job | None:
        """The job this request only repeats. Within one visitor turn the front may split what
        they said into several requests: there, only the same wording is a repeat."""
        earlier = self._latest.get(kind)
        if earlier is None or earlier.dropped == "provider":
            return None  # a call the provider itself withdrew was never answered
        if earlier.request.trace_id == turn_id:
            same = normalize(earlier.request.task) == normalize(task)
        else:
            same = not earlier.followed
        return earlier if same else None

    def _replace(self, turn_id: str) -> None:
        for job in self.jobs:
            # Two requests in one visitor turn are two things asked for together.
            if job.current and job.request.trace_id != turn_id:
                self.drop(job, "replaced")

    def drop(self, job: Job, why: str) -> None:
        """The visitor no longer waits for this job: stop its work."""
        if job.dropped is None:
            job.dropped, job.dropped_at = why, time.monotonic()
        if job.task is not None and not job.task.done():
            job.task.cancel()

    async def aclose(self, why: str) -> None:
        """The voice connection is over: nothing is left to hear a result."""
        for job in self.jobs:
            if job.running:
                self.drop(job, why)
        for job in self.jobs:
            if job.task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await job.task
                self.finish(job, await self.result(job), delivered=False)

    # --- the work -----------------------------------------------------------------------

    async def _work(
        self, job: Job, shop_cart: str | None, show: Callable[[list[UICommand]], None]
    ) -> DelegatedResult:
        request = job.request
        site = self._start.site
        try:
            async with asyncio.timeout(request.deadline_s):
                return await self._attempts(job, shop_cart, show)
        except TimeoutError:
            return self._outcome(job, "timeout", ("deadline",))
        except (StateUnavailable, UnknownSession) as error:
            return self._outcome(job, "failed", (type(error).__name__,))
        except Exception:
            # The front still gets an answer it can say; the cause is in the log.
            logger.exception("delegated work failed", site_id=site.site_id)
            return self._outcome(job, "failed", ("internal_error",))

    async def _attempts(
        self, job: Job, shop_cart: str | None, show: Callable[[list[UICommand]], None]
    ) -> DelegatedResult:
        request, site, policy = job.request, self._start.site, self._policy
        decided = by_rules(request.visitor_words) if request.visitor_words else None
        words_role: RoleName | None = (
            decided[0] if decided is not None and decided[0] != "ack" else None
        )
        decision = job.decision = policy.decide(
            request.capability,
            roles=site.roles,
            specialists=site.specialists,
            words_role=words_role,
            failed_before=request.capability in self._failed,
        )
        share = FIRST_ATTEMPT_SHARE if policy.escalate(decision, "") else 1.0
        turn, doubts = await self._attempt(
            job, decision, shop_cart, show, request.deadline_s * share
        )
        # A proposal is never prepared twice: what the first attempt offered stands.
        proposed = turn is not None and _proposed(turn.executions)
        # With the stronger model down, asking again would ask the same model twice.
        useful = turn is None or "strong" not in self._service.resting()
        stronger = policy.escalate(decision, doubts[0]) if doubts and not proposed else None
        if stronger and useful:
            job.decision = stronger
            again, doubts_again = await self._attempt(job, stronger, shop_cart, show, None)
            if again is not None or turn is None:
                turn, doubts = again, doubts_again
        if turn is None:
            status: DelegationStatus = "timeout" if doubts == ("timeout",) else "failed"
            return self._outcome(job, status, doubts)
        return self._answer(job, turn, doubts)

    async def _attempt(
        self,
        job: Job,
        decision: Decision,
        shop_cart: str | None,
        show: Callable[[list[UICommand]], None],
        limit_s: float | None,
    ) -> tuple[DelegatedTurn | None, tuple[str, ...]]:
        """One run, and what is doubtful about it (empty: nothing)."""
        started = time.monotonic()
        turn: DelegatedTurn | None = None
        error: str | None = None
        try:
            async with asyncio.timeout(limit_s):
                turn = await self._service.delegated(
                    self._start, job.request, decision, shop_cart=shop_cart, on_ui=show
                )
        except ModelError as failed:
            error = f"model_{failed.kind}"
        except ToolLoopLimit:
            error = "tool_loop"
        except TimeoutError:
            error = "timeout"
        usage = turn.result.usage if turn else None
        job.attempts.append(
            DelegationAttempt(
                turn_id=turn.result.turn_id if turn else None,
                model_tier=turn.tier if turn else decision.tier,
                model_id=turn.result.model.model_id if turn else None,
                ms=_ms(started),
                model_calls=turn.model_calls if turn else None,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                cost_usd=turn.result.cost_usd if turn else None,
                error=error,
            )
        )
        if turn is None:
            return None, (error or "failed",)
        if decision.tier == "strong" and turn.tier != "strong":
            # The stronger model was down and the ordinary one answered: the record says so.
            job.decision = replace(
                decision,
                path="hybrid_specialist",
                tier=turn.tier,
                escalation=f"{decision.escalation}:strong_unavailable",
            )
        job.tools += [e.name for e in turn.executions]
        return turn, doubts_about(job.request, turn)

    def _answer(self, job: Job, turn: DelegatedTurn, doubts: tuple[str, ...]) -> DelegatedResult:
        reply = turn.result.reply.strip()
        if {"unsupported_number", "amount_in_words"} & set(doubts):
            reply = ""  # its facts are still given: the front answers from those
        asks = reply.endswith(("?", "؟"))
        if "tools_failed" in doubts and not asks and _BROKE & {e.status for e in turn.executions}:
            reply = ""  # nothing was found out or prepared: the front says it did not work
        done = [e for e in turn.executions if e.status == "ok" and e.result is not None]
        facts = tuple(
            Fact(source=e.name, evidence_ids=_evidence_ids(e), data=e.result or {}) for e in done
        ) + tuple(turn.evidence)
        proposal = next((e for e in reversed(done) if _proposed([e])), None)
        refused = any((e.result or {}).get("status") == "refused" for e in done)
        workflow = proposal and (proposal.result or {}).get("workflow_id")
        action: NextAction = "none"
        if proposal:
            action = "confirm_on_card"
        elif asks:
            action = "answer_question"
        if not reply and not done:
            return self._outcome(job, "failed", doubts)
        return self._outcome(
            job, "refused" if refused and not proposal else "ok", doubts
        ).model_copy(
            update={
                "recommendation": reply,
                "facts": facts,
                "next_allowed_action": action,
                "workflow_id": workflow or None,
            }
        )

    def _outcome(
        self, job: Job, status: DelegationStatus, errors: tuple[str, ...] = ()
    ) -> DelegatedResult:
        decision = job.decision
        result = DelegatedResult(
            request_id=job.request.request_id,
            status=status,
            next_allowed_action="try_again" if status in ("failed", "timeout") else "none",
            confidence="low" if errors else "high",
            errors=errors,
        )
        if decision is None:
            return result
        return result.model_copy(
            update={
                "path": decision.path,
                "role": decision.role.name,
                "specialist": decision.specialist.name if decision.specialist else None,
                "model_tier": decision.tier,
                "escalation": decision.escalation,
            }
        )

    # --- records ------------------------------------------------------------------------

    def finish(self, job: Job, result: DelegatedResult, *, delivered: bool) -> None:
        """Write the job's record, once."""
        if job.recorded:
            return
        job.recorded = True
        request, scope = job.request, job.request.scope
        ended = job.finished_at or time.monotonic()
        known = [a for a in job.attempts if a.cost_usd is not None]
        self._record(
            DelegationRecord(
                at=datetime.now(UTC),
                delegation_id=request.request_id,
                turn_id=request.trace_id,
                connection_id=request.connection_id,
                tenant_id=scope.tenant_id,
                site_id=scope.site_id,
                session_id=request.session_id,
                generation=request.generation,
                mode=self._start.surface.mode,
                capability=request.capability,
                path=result.path,
                reason=job.decision.reason if job.decision else None,
                role=result.role,
                specialist=result.specialist,
                model_tier=result.model_tier,
                escalation=result.escalation,
                status=result.status,
                delivered=delivered,
                confidence=result.confidence,
                errors=list(result.errors),
                evidence_ids=list(result.evidence_ids),
                workflow_id=result.workflow_id,
                attempts=job.attempts,
                tools=job.tools,
                cost_usd=sum(a.cost_usd or 0 for a in known) if known else None,
                ms=round((ended - job.asked_at) * 1000, 1),
                filler_ms=_between(job.asked_at, job.filler_at),
                dropped=job.dropped,
                cancel_ms=_between(job.dropped_at, ended) if job.dropped_at else None,
            )
        )


def doubts_about(request: DelegationRequest, turn: DelegatedTurn) -> tuple[str, ...]:
    """Reasons not to trust a run, each a fact about it and not a model's opinion."""
    reply = turn.result.reply
    done = [e for e in turn.executions if e.status not in _NO_ANSWER]
    facts = [e.result for e in turn.executions if e.result] + [f.data for f in turn.evidence]
    doubts = []
    if invented := unsupported_numbers(reply, facts, turn.visitor_said):
        doubts.append("unsupported_number")
        logger.info("answer withheld", delegation_id=request.request_id, numbers=invented)
    elif amount_in_words(reply):
        doubts.append("amount_in_words")
    if turn.executions and not done:
        doubts.append("tools_failed")
    if any((e.result or {}).get("shop_accepts") for e in done) and _CONDITION.search(
        request.visitor_words.lower()
    ):
        doubts.append("condition_unseen")
    asks = reply.strip().endswith(("?", "؟"))
    if not turn.executions and not turn.evidence and not asks and request.capability != "other":
        doubts.append("no_evidence")
    return tuple(doubts)


def _proposed(executions: list[ToolExecution]) -> bool:
    return any(
        isinstance(v, (CartLineProposed, ReturnProposed)) for e in executions for v in e.events
    )


def _evidence_ids(execution: ToolExecution) -> tuple[str, ...]:
    """What a result is about, from its verified events and the shop's own ids in it."""
    ids: list[str] = []
    for event in execution.events:
        values = event.model_dump()
        ids += [f"product:{p}" for p in values.get("product_ids", [])]
        for key, label in (
            ("product_id", "product"),
            ("topic", "policy"),
            ("workflow_id", "workflow"),
            ("path", "page"),
        ):
            if values.get(key):
                ids.append(f"{label}:{values[key]}")
    if order := (execution.result or {}).get("order_id"):
        ids.append(f"order:{order}")
    return tuple(dict.fromkeys(ids)) or (f"tool:{execution.name}",)


def _refusal(request_id: str, code: str) -> DelegatedResult:
    return DelegatedResult(
        request_id=request_id,
        status="failed",
        next_allowed_action="try_again",
        confidence="low",
        errors=(code,),
    )


def _ms(since: float) -> float:
    return round((time.monotonic() - since) * 1000, 1)


def _between(start: float | None, end: float | None) -> float | None:
    return None if start is None or end is None else round((end - start) * 1000, 1)
