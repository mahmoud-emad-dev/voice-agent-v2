"""Turn endpoints: parse, call TurnService, map errors. No business rules here.

POST /api/v1/turns          one JSON result when the turn is complete.
POST /api/v1/turns/stream   the same turn as Server-Sent Events while it runs (see
                            domain/turns.py, "streamed turn events"); errors arrive as an
                            `error` event. If the client goes away, the turn is cancelled.
POST /api/v1/turns/{turn_id}/ui-acks   the widget's report on the turn's page commands.
POST /api/v1/cart/proposals/{proposal_id}/confirm   the visitor's click on a cart offer.
POST /api/v1/returns/{workflow_id}   the visitor's answer on a return card (confirm|cancel).

Each needs the visitor token (adapters/inbound/http/visitor.py): the site and visitor come
from it, so the bodies carry neither.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, HTTPException, Path, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from vagent.adapters.inbound.http.limits import TurnSlots, limit_turn
from vagent.adapters.inbound.http.visitor import VisitorScope, unauthorized
from vagent.application.ports import (
    ModelError,
    StateUnavailable,
    UnknownSession,
    UnknownVisitor,
    WorkflowPort,
)
from vagent.application.turn_service import SessionBusy, TurnService, UnknownSite
from vagent.domain.cart import CartConfirmResult
from vagent.domain.page import PageState
from vagent.domain.turns import (
    MAX_MESSAGE_CHARS,
    CartConfirmRequest,
    TurnEvent,
    TurnFailed,
    TurnRequest,
    TurnResult,
    UIAck,
    UIAckRequest,
)
from vagent.domain.workflows import UnknownWorkflow, UserEvent, WorkflowStatus

logger = structlog.stdlib.get_logger("vagent.http")

router = APIRouter(prefix="/api/v1", tags=["turns"])

_SESSION_ID = r"^[A-Za-z0-9_-]{16,64}$"


class TurnBody(BaseModel):
    """A turn as the widget sends it; site and visitor come from its token."""

    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, pattern=_SESSION_ID)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    page: PageState | None = None
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)

    def request(self, scope: VisitorScope) -> TurnRequest:
        return TurnRequest(
            site_id=scope.site_id,
            visitor_id=scope.visitor_id,
            session_id=self.session_id,
            message=self.message,
            page=self.page,
            shop_cart=self.shop_cart,
        )


class UIAckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(pattern=_SESSION_ID)
    acks: list[UIAck] = Field(min_length=1, max_length=20)


class CartConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(pattern=_SESSION_ID)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    # Commerce sites: the storefront's cart token in this browser (never logged).
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)


# Provider failures are ours, not the caller's: they map to 5xx with a stable code.
_MODEL_ERRORS = {
    "timeout": (status.HTTP_504_GATEWAY_TIMEOUT, "model_timeout"),
    "rate_limited": (status.HTTP_503_SERVICE_UNAVAILABLE, "model_rate_limited"),
}


@router.post(
    "/turns",
    responses={
        401: {"description": "missing, invalid or expired visitor token, or unknown visitor"},
        404: {"description": "unknown or expired session"},
        409: {"description": "a turn for this session is still running"},
        429: {"description": "a rate limit or the daily turn cap; see Retry-After"},
        502: {},
        503: {"description": "too many turns at once (busy), or the database is away"},
        504: {},
    },
)
async def create_turn(body: TurnBody, scope: VisitorScope, request: Request) -> TurnResult:
    slots: TurnSlots = request.app.state.turn_slots
    slots.take()
    service: TurnService = request.app.state.turn_service
    try:
        limit_turn(request, scope.site_id)
        return await service.handle(body.request(scope))
    except UnknownVisitor as error:
        # The visitor was deleted since the token was made: the widget asks for a new one.
        raise unauthorized("unknown_visitor") from error
    except UnknownSite as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_site"}) from error
    except UnknownSession as error:
        # The client starts a new conversation (no session id) after this.
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_session"}) from error
    except SessionBusy as error:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "session_busy"}) from error
    except ModelError as error:
        code, name = _MODEL_ERRORS.get(error.kind, (status.HTTP_502_BAD_GATEWAY, "model_error"))
        raise HTTPException(code, {"code": name, "kind": error.kind}) from error
    finally:
        slots.free()


@router.post(
    "/turns/{turn_id}/ui-acks",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "unknown or expired session"}},
)
async def ui_acks(
    turn_id: Annotated[str, Path(pattern=r"^[a-f0-9]{16}$")],
    body: UIAckBody,
    scope: VisitorScope,
    request: Request,
) -> None:
    service: TurnService = request.app.state.turn_service
    acks = UIAckRequest(
        site_id=scope.site_id,
        visitor_id=scope.visitor_id,
        session_id=body.session_id,
        acks=body.acks,
    )
    try:
        await service.record_ui_acks(turn_id, acks)
    except UnknownSession as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_session"}) from error


@router.post(
    "/cart/proposals/{proposal_id}/confirm",
    responses={404: {"description": "unknown or expired session"}},
)
async def confirm_cart(
    proposal_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{8,32}$")],
    body: CartConfirmBody,
    scope: VisitorScope,
    request: Request,
) -> CartConfirmResult:
    """Only this endpoint changes the cart, and only for a proposal of this session.

    A repeat (double click, retry) answers `already_added` and changes nothing.
    """
    service: TurnService = request.app.state.turn_service
    click = CartConfirmRequest(
        site_id=scope.site_id,
        visitor_id=scope.visitor_id,
        session_id=body.session_id,
        idempotency_key=body.idempotency_key,
        shop_cart=body.shop_cart,
    )
    try:
        done = await service.confirm_cart(proposal_id, click)
    except UnknownSession as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_session"}) from error
    return CartConfirmResult(
        status=done.status,
        line=done.line,
        cart_count=done.cart.count if done.cart else None,
        subtotal=done.cart.subtotal if done.cart else None,
        detail=done.detail or None,
    )


class ReturnDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["confirm", "cancel"]
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")


class ReturnDecisionResult(BaseModel):
    """`busy`: another click on the same card is being applied; ask again shortly."""

    status: WorkflowStatus
    reason: str | None = None
    return_id: str | None = None
    busy: bool = False


@router.post(
    "/returns/{workflow_id}",
    responses={404: {"description": "no such return request for this visitor"}},
)
async def decide_return(
    workflow_id: Annotated[str, Path(pattern=r"^[0-9a-f-]{36}$")],
    body: ReturnDecisionBody,
    scope: VisitorScope,
    request: Request,
) -> ReturnDecisionResult:
    """Only this endpoint sends a return, and only for this visitor's own request. A repeat
    (double click, retry, another key) answers the state as it is and sends nothing again."""
    workflows: WorkflowPort | None = request.app.state.returns.get(scope.site_id)
    if workflows is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_return"})
    event = UserEvent(type=body.decision, key=body.idempotency_key)
    try:
        state = await workflows.resume(scope, workflow_id, event)
    except UnknownWorkflow as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_return"}) from error
    except StateUnavailable as error:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, {"code": "state_unavailable"}
        ) from error
    return ReturnDecisionResult(
        status=state.status,
        reason=state.reason,
        return_id=state.receipt.return_id if state.receipt else None,
        busy=state.busy,
    )


# Stream error codes: what the client should do. Retryable ones may be sent again as is.
_RETRYABLE = {
    "session_busy",
    "state_unavailable",
    "model_timeout",
    "model_rate_limited",
    "model_error",
}


@router.post(
    "/turns/stream",
    response_class=StreamingResponse,
    responses={
        401: {"description": "missing, invalid or expired visitor token"},
        429: {"description": "a rate limit or the daily turn cap; see Retry-After"},
        503: {"description": "too many turns at once (busy); see Retry-After"},
    },
)
async def stream_turn(body: TurnBody, scope: VisitorScope, request: Request) -> StreamingResponse:
    # Token and limits answer before the stream starts, so the client sees a plain 401, 429
    # or 503.
    slots: TurnSlots = request.app.state.turn_slots
    slots.take()
    try:
        limit_turn(request, scope.site_id)
    except HTTPException:
        slots.free()
        raise
    turn = body.request(scope)
    service: TurnService = request.app.state.turn_service
    queue: asyncio.Queue[TurnEvent | None] = asyncio.Queue()

    async def run() -> None:
        try:
            await service.handle(turn, emit=queue.put_nowait)
        except Exception as error:
            code = _stream_code(error)
            if code == "internal_error":
                logger.exception("streamed turn failed")
            queue.put_nowait(TurnFailed(code=code, retryable=code in _RETRYABLE))
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    task.add_done_callback(lambda _: slots.free())  # however it ends, started or not

    async def events() -> AsyncIterator[str]:
        try:
            while (event := await queue.get()) is not None:
                yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"
        finally:
            if not task.done():  # the client left: stop the turn (nothing is stored)
                task.cancel()

    # no-cache and no proxy buffering: each event must reach the browser as it happens.
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)


def _stream_code(error: Exception) -> str:
    match error:
        case UnknownSite():
            return "unknown_site"
        case UnknownSession():
            return "unknown_session"
        case UnknownVisitor():
            return "unknown_visitor"
        case SessionBusy():
            return "session_busy"
        case StateUnavailable():
            return "state_unavailable"
        case ModelError():
            return _MODEL_ERRORS.get(error.kind, (0, "model_error"))[1]
    return "internal_error"
