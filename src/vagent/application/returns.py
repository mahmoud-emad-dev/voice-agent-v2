"""The return request's business steps, shared by every workflow engine.

The engines differ only in how they keep state and order the steps (a PostgreSQL state
machine, a LangGraph graph); what a valid return is and how the shop is asked live here,
once. The shop is the authority: each check reads it live, nothing is taken from the model.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog

from vagent.application.ports import CommercePort, StateUnavailable, WorkflowPort
from vagent.domain.commerce import CommerceError, ReturnReceipt
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site
from vagent.domain.workflows import RejectReason, ReturnCase, ReturnRequest

logger = structlog.stdlib.get_logger("vagent.returns")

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


async def run_recovery(
    workflows: Mapping[str, WorkflowPort], sites: Mapping[str, Site], every_s: float
) -> None:
    """Finish what a crash or a lost answer left pending: at startup, then every `every_s`.
    Without it such a return would wait for the visitor to click again."""
    while True:
        for site_id, workflow in workflows.items():
            scope = Scope(tenant_id=sites[site_id].tenant_id, site_id=site_id)
            try:
                moved = await workflow.recover(scope)
            except StateUnavailable as error:
                logger.warning("return recovery skipped", site_id=site_id, reason=str(error))
                continue
            except Exception:
                # One bad row or shop answer must not end recovery for every later return.
                logger.exception("return recovery failed", site_id=site_id)
                continue
            if moved:
                logger.info(
                    "returns recovered", site_id=site_id, outcomes=[state.status for state in moved]
                )
        await asyncio.sleep(every_s)
