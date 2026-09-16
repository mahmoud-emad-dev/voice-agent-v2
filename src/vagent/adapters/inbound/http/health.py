"""Infrastructure health endpoints (unversioned, no business logic).

- live:  the process can answer HTTP. Does no work so it stays cheap under load.
- ready: startup has finished and the app accepts traffic. P0 has no external
         dependencies, so it checks only the readiness flag the lifespan sets.
"""

from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

router = APIRouter(prefix="/health", tags=["health"])


class HealthStatus(BaseModel):
    status: Literal["ok", "ready", "not_ready"]


@router.get("/live")
async def live() -> HealthStatus:
    return HealthStatus(status="ok")


@router.get("/ready", responses={503: {"model": HealthStatus}})
async def ready(request: Request, response: Response) -> HealthStatus:
    if request.app.state.ready is True:
        return HealthStatus(status="ready")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthStatus(status="not_ready")
