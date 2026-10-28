"""Infrastructure health endpoints (unversioned, no business logic).

- live:  the process can answer HTTP. Does no work so it stays cheap under load.
- ready: every startup part is loaded (model, sites, catalogs, retrieval index, turn
         service) and the app accepts traffic. Until then it answers 503 and names the
         parts still missing, so a deploy that waits on it can say what it waits for.
         Part names only: never a value, path or key.
"""

from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

router = APIRouter(prefix="/health", tags=["health"])

# What startup loads, in order (the lifespan appends each to `app.state.loaded`). A dense
# retrieval index can take minutes to build on a cold cache, so "retrieval" is the part a
# deploy most often waits on.
STARTUP_PARTS = ("model", "sites", "catalogs", "retrieval", "turns")


class HealthStatus(BaseModel):
    status: Literal["ok", "ready", "not_ready"]


class ReadyStatus(HealthStatus):
    missing: list[str] = []


@router.get("/live")
async def live() -> HealthStatus:
    return HealthStatus(status="ok")


@router.get("/ready", responses={503: {"model": ReadyStatus}})
async def ready(request: Request, response: Response) -> ReadyStatus:
    loaded = request.app.state.loaded
    missing = [part for part in STARTUP_PARTS if part not in loaded]
    if not missing:
        return ReadyStatus(status="ready")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyStatus(status="not_ready", missing=missing)
