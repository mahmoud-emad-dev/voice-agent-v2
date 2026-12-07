"""Infrastructure health endpoints (unversioned, no business logic).

- live:  the process can answer HTTP. Does no work so it stays cheap under load.
- ready: every startup part is loaded (database, model, sites, catalogs, retrieval index,
         turn service) and the app accepts traffic. Until then it answers 503 and names the
         parts still missing, so a deploy that waits on it can say what it waits for.
         Part names only: never a value, path or key. With a database configured, every
         probe also asks it (a short query, bounded in time): unreachable, or a schema not at
         the version this release needs, is "database" missing.
         `degraded` names what is down or resting while the service still serves: a model or
         a voice lane whose provider just failed, or the LiveKit server. It never makes the
         service not ready: a restart or a rollback would not bring a provider back.
"""

import asyncio
import contextlib
import time
from typing import Literal
from urllib.parse import urlsplit

import structlog
from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from vagent.adapters.outbound.postgres.database import DatabaseNotReady, check_schema

router = APIRouter(prefix="/health", tags=["health"])

# What startup loads, in order (the lifespan appends each to `app.state.loaded`). A dense
# retrieval index can take minutes to build on a cold cache, so "retrieval" is the part a
# deploy most often waits on.
STARTUP_PARTS = ("database", "model", "sites", "catalogs", "retrieval", "turns")

logger = structlog.stdlib.get_logger("vagent.health")


class HealthStatus(BaseModel):
    status: Literal["ok", "ready", "not_ready"]


class ReadyStatus(HealthStatus):
    missing: list[str] = []
    degraded: list[str] = []


@router.get("/live")
async def live() -> HealthStatus:
    return HealthStatus(status="ok")


@router.get("/ready", responses={503: {"model": ReadyStatus}})
async def ready(request: Request, response: Response) -> ReadyStatus:
    loaded = request.app.state.loaded
    missing = [part for part in STARTUP_PARTS if part not in loaded]
    engine = request.app.state.database
    if not missing and engine is not None:
        try:
            await check_schema(engine, timeout_s=2.0)
        except DatabaseNotReady as error:
            logger.warning("database not ready", reason=str(error))
            missing = ["database"]
    if not missing:
        return ReadyStatus(status="ready", degraded=await _degraded(request))
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyStatus(status="not_ready", missing=missing)


async def _degraded(request: Request) -> list[str]:
    state = request.app.state
    now = time.monotonic()
    parts = [f"model:{tier}" for tier in state.turn_service.resting()]
    parts += [f"voice:{lane}" for lane, until in state.voice_lane_rests.items() if until > now]
    livekit = state.settings.livekit
    if livekit.ready and livekit.url and not await _reachable(livekit.url):
        parts.append("livekit")
    return parts


async def _reachable(url: str) -> bool:
    """Whether something accepts connections there: no login, no room."""
    address = urlsplit(url)
    port = address.port or (443 if address.scheme == "wss" else 80)
    try:
        async with asyncio.timeout(1):
            _, writer = await asyncio.open_connection(address.hostname, port)
    except OSError, TimeoutError:
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True
