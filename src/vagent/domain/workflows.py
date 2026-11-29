"""Durable workflows: a consequential flow that waits for the visitor and survives restarts.

One kind today, the return request:

    start -> validate -> awaiting_confirmation -> (the visitor's click) confirm -> revalidate
          -> effect_pending -> the shop records the return, once -> completed (receipt)

and its other ends: rejected (a check failed), cancelled (the visitor said no), expired (no
click in time), failed (the shop refused). The model only proposes: it starts a workflow
with what the visitor said; the click on the card, through a verified endpoint, is the one
thing that moves it to the effect. Typed per kind, not a generic dict of steps.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.commerce import OrderProof, ReturnReason, ReturnReceipt
from vagent.domain.sessions import Scope

WorkflowStatus = Literal[
    "awaiting_confirmation",
    "effect_pending",  # the effect may have been sent: only recovery moves it on
    "completed",
    "rejected",
    "cancelled",
    "expired",
    "failed",
]
FINAL: frozenset[WorkflowStatus] = frozenset(
    {"completed", "rejected", "cancelled", "expired", "failed"}
)

# Why a return cannot be made. Checked at start and again just before the effect.
RejectReason = Literal[
    "order_not_found",
    "not_completed",
    "window_passed",
    "item_not_in_order",
    "too_many",
    "already_requested",
    "shop_unavailable",
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReturnRequest(_Frozen):
    """What the visitor asked for, as the model passed it on. Not trusted: every field is
    checked against the shop before anything is proposed, and again before the effect."""

    proof: OrderProof
    item: str = Field(min_length=1, max_length=200)
    quantity: int = Field(default=1, ge=1, le=20)
    reason: ReturnReason


class ReturnCase(_Frozen):
    """A request the shop's facts allow: what the card shows and the effect sends."""

    order_id: int
    item: str
    quantity: int
    reason: ReturnReason


class WorkflowState(_Frozen):
    workflow_id: str
    scope: Scope
    # The conversation it was started in: provenance only.
    session_id: str | None
    status: WorkflowStatus
    # None once final: the proof of the order is kept only as long as it is needed.
    request: ReturnRequest | None
    case: ReturnCase | None = None
    # A RejectReason, or the shop's refusal for `failed`. "shop_unavailable" on a workflow
    # that is not final: the shop could not be asked now, nothing was decided.
    reason: str | None = None
    receipt: ReturnReceipt | None = None
    history: tuple[WorkflowStatus, ...] = ()
    created_at: datetime
    expires_at: datetime
    # True when another confirmation of the same workflow holds it right now: this event
    # changed nothing, the state shown is from before it.
    busy: bool = False

    @property
    def final(self) -> bool:
        return self.status in FINAL


class UserEvent(_Frozen):
    """The visitor's answer to a proposal, from the verified endpoint. `key` is the click's
    idempotency key (kept for the record; the state itself makes repeats harmless)."""

    type: Literal["confirm", "cancel"]
    key: str = Field(min_length=1, max_length=100)


class UnknownWorkflow(Exception):
    """No workflow with that id in this scope (another visitor's id looks the same)."""
