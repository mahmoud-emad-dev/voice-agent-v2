"""Turn endpoints: parse, call TurnService, map errors. No business rules here.

POST /api/v1/turns          one JSON result when the turn is complete.
POST /api/v1/turns/stream   the same turn as Server-Sent Events while it runs (see
                            domain/turns.py, "streamed turn events"); errors arrive as an
                            `error` event. If the client goes away, the turn is cancelled.
"""

import asyncio
from collections.abc import AsyncIterator

import structlog
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from vagent.application.ports import ModelError, UnknownSession
from vagent.application.turn_service import SessionBusy, TurnService, UnknownSite
from vagent.domain.turns import TurnEvent, TurnFailed, TurnRequest, TurnResult

logger = structlog.stdlib.get_logger("vagent.http")

router = APIRouter(prefix="/api/v1", tags=["turns"])

# Provider failures are ours, not the caller's: they map to 5xx with a stable code.
_MODEL_ERRORS = {
    "timeout": (status.HTTP_504_GATEWAY_TIMEOUT, "model_timeout"),
    "rate_limited": (status.HTTP_503_SERVICE_UNAVAILABLE, "model_rate_limited"),
}


@router.post(
    "/turns",
    responses={
        404: {"description": "unknown site, or unknown or expired session"},
        409: {"description": "a turn for this session is still running"},
        502: {},
        503: {},
        504: {},
    },
)
async def create_turn(body: TurnRequest, request: Request) -> TurnResult:
    service: TurnService = request.app.state.turn_service
    try:
        return await service.handle(body)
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


# Stream error codes: what the client should do. Retryable ones may be sent again as is.
_RETRYABLE = {"session_busy", "model_timeout", "model_rate_limited", "model_error"}


@router.post("/turns/stream", response_class=StreamingResponse)
async def stream_turn(body: TurnRequest, request: Request) -> StreamingResponse:
    service: TurnService = request.app.state.turn_service
    queue: asyncio.Queue[TurnEvent | None] = asyncio.Queue()

    async def run() -> None:
        try:
            await service.handle(body, emit=queue.put_nowait)
        except Exception as error:
            code = _stream_code(error)
            if code == "internal_error":
                logger.exception("streamed turn failed")
            queue.put_nowait(TurnFailed(code=code, retryable=code in _RETRYABLE))
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())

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
        case SessionBusy():
            return "session_busy"
        case ModelError():
            return _MODEL_ERRORS.get(error.kind, (0, "model_error"))[1]
    return "internal_error"
