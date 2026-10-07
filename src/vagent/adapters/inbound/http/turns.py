"""POST /api/v1/turns: parse, call TurnService, map errors. No business rules here."""

from fastapi import APIRouter, HTTPException, Request, status

from vagent.application.ports import ModelError, UnknownSession
from vagent.application.turn_service import SessionBusy, TurnService, UnknownSite
from vagent.domain.turns import TurnRequest, TurnResult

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
