"""Delegated work: what a voice front asks the backend to do, and what it gets back.

The front sends a short task and a capability, nothing else. Who the visitor is, which site
and session this is, and what may be done are the application's own values, filled in here by
the coordinator (application/delegation.py), never read from the model's arguments.

The result carries verified facts (what the tools returned), not a model's word for them.
The front may shorten or rephrase it; a fact it states must be in it.
"""

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.roles import ModelTier, RoleName
from vagent.domain.sessions import Scope

# What the front may ask for. It picks the kind of work, not the tools or the authority.
Capability = Literal["products", "policies", "orders", "returns", "help", "other"]
VoiceExecutionMode = Literal["direct", "hybrid", "auto"]
ExecutionPath = Literal[
    "direct", "hybrid_role", "hybrid_specialist", "hybrid_specialist_strong_model"
]
# ok: answered. refused: the shop's facts do not allow it. failed: no usable answer.
# timeout: past its deadline. cancelled: stopped before it finished. stale: it finished
# after the visitor had moved on, and is neither spoken nor shown.
DelegationStatus = Literal["ok", "refused", "failed", "timeout", "cancelled", "stale"]
NextAction = Literal["confirm_on_card", "answer_question", "try_again", "none"]

MAX_TASK_CHARS = 500
MAX_PRESENTED_CHARS = 4000  # of facts given to the voice front with one answer


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DelegationRequest(_Frozen):
    # Names this piece of work: its cancellation, its staleness and its records use it.
    request_id: str
    trace_id: str  # the voice turn that asked
    connection_id: str
    scope: Scope
    session_id: str
    # The order of requests within one voice connection: a later one may replace an earlier.
    generation: int
    capability: Capability
    # The front's own wording of the task. Model text: a hint for the worker, never proof of
    # what the visitor said.
    task: str = Field(max_length=MAX_TASK_CHARS)
    # The visitor's words as transcribed; empty when the transcript has not arrived.
    visitor_words: str = ""
    deadline_s: float = Field(gt=0)


class Fact(_Frozen):
    """One verified tool result, with the ids of what it is about."""

    source: str  # the tool that returned it, or "shop_policy" for evidence loaded up front
    evidence_ids: tuple[str, ...] = ()
    data: dict[str, Any]


class DelegatedResult(_Frozen):
    request_id: str
    status: DelegationStatus
    # What to tell the visitor, written by the worker; empty when it was withheld because it
    # stated a number no fact supports.
    recommendation: str = ""
    facts: tuple[Fact, ...] = ()
    next_allowed_action: NextAction = "none"
    confidence: Literal["high", "low"] = "high"
    errors: tuple[str, ...] = ()
    workflow_id: str | None = None  # a return that waits for the visitor's click
    path: ExecutionPath = "hybrid_role"
    role: RoleName = "general"
    specialist: str | None = None
    model_tier: ModelTier = "cheap"
    escalation: str | None = None  # why the stronger model was used

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(i for fact in self.facts for i in fact.evidence_ids))

    def for_presenter(self) -> dict[str, Any]:
        """What the front's model reads: the answer and its facts, without internals. Every
        word here is paid for on each later turn of the voice connection, so a policy read up
        front is left out once an answer rests on it, and facts past the limit are dropped
        whole (the answer was checked against all of them)."""
        facts: list[dict[str, Any]] = []
        room = MAX_PRESENTED_CHARS
        for fact in self.facts:
            if fact.source == "shop_policy" and self.recommendation:
                continue
            room -= len(json.dumps(fact.data, ensure_ascii=False, default=str))
            if room < 0:
                break
            facts.append(fact.data)
        shown: dict[str, Any] = {
            "status": self.status,
            "answer": self.recommendation or None,
            "facts": facts or None,
            "next_allowed_action": self.next_allowed_action,
            "certain": self.confidence == "high",
            "note": _NOTES.get(self.status, _NOTES["ok"]),
        }
        return {k: v for k, v in shown.items() if v is not None}


_NOTES: dict[str, str] = {
    "ok": (
        "Say the answer in your own short words. State only facts, names and numbers that are "
        "here. Nothing was bought, added, returned or refunded."
    ),
    "refused": "The shop does not allow this. Say why, from the facts here; promise nothing.",
    "failed": "No answer was found. Say you could not check it now; state no shop fact.",
    "timeout": "The shop did not answer in time. Say so and offer to try again.",
    "cancelled": "This was stopped. Do not mention it.",
    "stale": "The visitor has moved on. Do not mention it.",
}
