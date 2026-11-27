"""The return request's business steps, shared by every workflow engine.

The engines differ only in how they keep state and order the steps (a PostgreSQL state
machine, a LangGraph graph); what a valid return is and how the shop is asked live here,
once. The shop is the authority: each check reads it live, nothing is taken from the model.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from vagent.application.ports import CommercePort
from vagent.domain.commerce import CommerceError, ReturnReceipt
from vagent.domain.workflows import RejectReason, ReturnCase, ReturnRequest

# Order statuses a return can be made from: delivered, by the shop's own word.
_RETURNABLE = "completed"


async def check(
    shop: CommercePort, request: ReturnRequest, window: timedelta, now: datetime
) -> ReturnCase | RejectReason:
    """The case the shop allows right now, or why not. Run at start (before proposing) and
    again just before the effect: the order may have changed while the visitor decided."""
    try:
        order = await shop.order(request.proof)
        if order is None:
            return "order_not_found"
        # A completed order the shop gives no completion time for cannot be placed in the
        # window: treated as not completed rather than guessed.
        if order.status != _RETURNABLE or order.completed_at is None:
            return "not_completed"
        if now - order.completed_at > window:
            return "window_passed"
        line = next((x for x in order.items if x.name == request.item), None)
        if line is None:
            return "item_not_in_order"
        if request.quantity > line.quantity:
            return "too_many"
        held = await shop.returns(request.proof)
    except CommerceError:
        return "shop_unavailable"
    if any(r.item == request.item for r in held):
        return "already_requested"
    return ReturnCase(
        order_id=order.order_id,
        item=request.item,
        quantity=request.quantity,
        reason=request.reason,
    )


async def find(shop: CommercePort, request: ReturnRequest, reference: str) -> ReturnReceipt | None:
    """The return this workflow already made, if the shop has it: how a lost answer or a
    crash after the effect is reconciled instead of sent again. Raises CommerceError."""
    held = await shop.returns(request.proof)
    return next((r for r in held if r.reference == reference), None)


async def send(
    shop: CommercePort, case: ReturnCase, request: ReturnRequest, reference: str
) -> ReturnReceipt:
    """The effect: ask the shop to record the return, once. The caller has claimed the
    workflow and saved effect_pending first, so a crash here is found by `find` on recovery.
    Raises CommerceError (refused) or EffectOutcomeUnknown (no answer)."""
    return await shop.request_return(
        request.proof, case.item, case.quantity, case.reason, reference
    )


@dataclass(frozen=True)
class ReturnsDesk:
    """A site that takes return requests: its shop and its return window."""

    shop: CommercePort
    window: timedelta
