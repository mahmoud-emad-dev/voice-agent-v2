"""Voice endpoints: a short-lived ticket over authenticated HTTP, then one WebSocket.

POST /api/v1/voice/tickets  (visitor token)  -> {ticket, expires_in_s, path}
WS   /api/v1/voice/ws        first frame {"type": "start", "ticket": ..., ...}

Why a ticket: browsers cannot set an Authorization header on a WebSocket, and the visitor
token must not ride in a URL that proxies may log. The ticket is random, single use, valid
for seconds and bound server-side to the tenant, site, visitor and (when given) session of
the token that asked for it; it travels inside the socket, never in the URL. A site that
lists its storefront origins also gets the socket's Origin checked (browsers send it and
scripts cannot change it), as its bootstrap does.

Lanes. The site's voice profile names a lane ("native" or "cascade") and may name a
fallback; each session starts on the first of them whose providers this deployment has
configured (`voice_lane`), and stays on it. Both lanes speak the same browser protocol.

Frames after start. Browser -> server: binary = microphone audio (16-bit mono PCM at the
`input_rate` the server announced); JSON `{"type": "mic_pause"}`, `{"type": "stop"}`,
`{"type": "shop_cart", "token": ...}`, `{"type": "metric", ...}` (the browser's own timings).
Server -> browser: binary = model audio (16-bit mono PCM at `output_rate`); JSON `ready`,
`state`, `heard`, `said`, `tool`, `ui`, `interrupted`, `turn_done`, `error`, `closed`.
"""

import asyncio
import contextlib
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vagent.adapters.inbound.http.limits import limit_turn
from vagent.adapters.inbound.http.visitor import VisitorScope
from vagent.application.cascade import CascadeSession, CascadeSetup
from vagent.application.ports import (
    StateUnavailable,
    UnknownSession,
    UnknownVisitor,
    VoiceUsageStore,
)
from vagent.application.speech import SttConfig, TtsVoice, catalog_keyterms
from vagent.application.turn_service import SessionBusy, UnknownSite
from vagent.application.voice import VoiceClient, VoiceSession
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site, VoiceProfile
from vagent.domain.turns import TurnRequest
from vagent.observability.measurement import VoiceClientMetric

logger = structlog.stdlib.get_logger("vagent.voice")

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])

_SESSION_ID = r"^[A-Za-z0-9_-]{16,64}$"
_MAX_AUDIO_FRAME = 32000  # one second of 16 kHz audio; the widget sends 100 ms frames

Lane = Literal["native", "cascade"]
Session = VoiceSession | CascadeSession


def voice_lane(profile: VoiceProfile | None, state: Any) -> Lane | None:
    """The lane a new session of this site starts on: its own lane if this deployment can
    run it, else its fallback lane if it can; None when voice cannot start at all."""
    if profile is None:
        return None
    for lane in (profile.lane, profile.fallback_lane):
        if lane == "native" and state.voice_port is not None:
            return "native"
        if lane == "cascade" and state.stt_port is not None and state.tts_port is not None:
            return "cascade"
    return None


@dataclass(frozen=True)
class Ticket:
    scope: Scope
    session_id: str | None
    expires: float


class VoiceTickets:
    """Single-use tickets in this process (one worker per deployment)."""

    def __init__(self, ttl_s: float) -> None:
        self._ttl = ttl_s
        self._tickets: dict[str, Ticket] = {}

    def issue(self, scope: Scope, session_id: str | None) -> str:
        now = time.monotonic()
        self._tickets = {k: t for k, t in self._tickets.items() if t.expires > now}
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = Ticket(scope, session_id, now + self._ttl)
        return ticket

    def redeem(self, ticket: str) -> Ticket | None:
        found = self._tickets.pop(ticket, None)
        return found if found and found.expires > time.monotonic() else None


class TicketBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, pattern=_SESSION_ID)


class TicketAnswer(BaseModel):
    ticket: str
    expires_in_s: int
    path: str


@router.post(
    "/tickets",
    responses={
        401: {"description": "missing, invalid or expired visitor token"},
        404: {"description": "voice is not offered on this site"},
        429: {"description": "a rate limit, the daily turn cap or the daily voice time"},
        503: {"description": "voice is busy or off"},
    },
)
async def ticket(body: TicketBody, scope: VisitorScope, request: Request) -> TicketAnswer:
    state = request.app.state
    site: Site = state.sites[scope.site_id]
    if site.voice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "voice_unavailable"})
    if voice_lane(site.voice, state) is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, {"code": "voice_off"})
    limit_turn(request, scope.site_id)  # a voice connection counts as a turn for the limits
    usage: VoiceUsageStore = state.voice_usage
    mine, site_total = await usage.today(scope)
    settings = state.settings.voice
    if mine >= settings.visitor_daily_s or site_total >= settings.site_daily_s:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, {"code": "voice_daily_cap"})
    tickets: VoiceTickets = state.voice_tickets
    return TicketAnswer(
        ticket=tickets.issue(scope, body.session_id),
        expires_in_s=state.settings.voice.ticket_ttl_s,
        path="/api/v1/voice/ws",
    )


class StartFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^start$")
    ticket: str = Field(min_length=10, max_length=100)
    page: PageState | None = None
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)


class _Socket(VoiceClient):
    def __init__(self, socket: WebSocket) -> None:
        self._socket = socket
        self.bytes_out = 0
        self._lock = asyncio.Lock()  # one frame at a time on the socket

    async def audio(self, pcm: bytes) -> None:
        self.bytes_out += len(pcm)
        async with self._lock:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                await self._socket.send_bytes(pcm)

    async def message(self, kind: str, **fields: Any) -> None:
        text = json.dumps({"type": kind, **fields}, ensure_ascii=False)
        self.bytes_out += len(text)
        async with self._lock:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                await self._socket.send_text(text)


@router.websocket("/ws")
async def voice_socket(socket: WebSocket) -> None:
    state = socket.app.state
    await socket.accept()
    client = _Socket(socket)
    try:
        async with asyncio.timeout(10):
            start = StartFrame.model_validate_json(await socket.receive_text())
    except TimeoutError, ValidationError, WebSocketDisconnect, KeyError:
        await _refuse(socket, client, "bad_start")
        return
    found = state.voice_tickets.redeem(start.ticket)
    site: Site | None = state.sites.get(found.scope.site_id) if found else None
    lane = voice_lane(site.voice, state) if site else None
    if found is None or site is None or site.voice is None or lane is None:
        await _refuse(socket, client, "invalid_ticket")
        return
    origin = socket.headers.get("origin")
    if site.allowed_origins and origin not in site.allowed_origins:
        await _refuse(socket, client, "origin_not_allowed")
        return
    sessions: dict[str, Session] = state.voice_sessions
    request = TurnRequest(
        site_id=site.site_id,
        visitor_id=found.scope.visitor_id,
        session_id=found.session_id,
        message="voice",
        page=start.page,
        shop_cart=start.shop_cart,
    )
    voice = _session(lane, site.voice, request, client, state)
    try:
        await voice.begin()
    except UnknownSession, UnknownSite, UnknownVisitor:
        await _refuse(socket, client, "unknown_session")
        return
    except SessionBusy:
        await _refuse(socket, client, "session_busy")
        return
    except StateUnavailable:
        await _refuse(socket, client, "state_unavailable")
        return
    session_id = voice.session_id or ""
    # Counted after begin() and with no await before registering, so concurrent starts
    # cannot pass the cap together; the connection this one replaces does not count.
    if len(sessions) - (session_id in sessions) >= state.settings.voice.max_connections:
        await _refuse(socket, client, "voice_busy")
        return
    # A reconnecting browser replaces its earlier connection: never two voice writers.
    if earlier := sessions.get(session_id):
        earlier.stop("superseded")
    sessions[session_id] = voice
    runner = asyncio.create_task(voice.run())
    opened = time.monotonic()
    try:
        await _pump(socket, voice, runner, state)
    finally:
        voice.stop("visitor")
        await runner
        with contextlib.suppress(StateUnavailable):  # a lost count must not break the close
            await state.voice_usage.add(found.scope, round(time.monotonic() - opened))
        if sessions.get(session_id) is voice:
            del sessions[session_id]
        with contextlib.suppress(RuntimeError):
            await socket.close()


def _session(
    lane: Lane, profile: VoiceProfile, request: TurnRequest, client: VoiceClient, state: Any
) -> Session:
    language = profile.language_code or "multi"  # set for cascade (VoiceProfile checks)
    # The site's catalog as it is now (a synchronized shop's swaps in at each sync).
    catalog = state.catalogs.get(request.site_id)
    keyterms = catalog_keyterms(catalog.catalog) if catalog else ()
    stt = SttConfig(language=profile.stt_language or language, keyterms=keyterms)
    if lane == "native":
        return VoiceSession(
            port=state.voice_port,
            service=state.turn_service,
            request=request,
            profile=profile,
            client=client,
            record=state.voice_recorder,
            pricing=state.voice_pricing,
            max_reconnects=state.settings.voice.max_reconnects,
            # Word evidence on the native lane: the configured speech-to-text hears only
            # the speech held over the agent (none configured: the length rule decides).
            words=state.stt_port,
            words_config=stt,
        )
    return CascadeSession(
        stt=state.stt_port,
        tts=state.tts_port,
        service=state.turn_service,
        request=request,
        setup=CascadeSetup(
            stt=stt,
            voice=TtsVoice(voice=profile.tts_voice, language=language),
            barge_in_ms=profile.barge_in_ms,
            barge_in_dbfs=profile.barge_in_dbfs,
            pause_on_speech=profile.pause_on_speech,
            barge_in_words=profile.barge_in_words,
            max_session_s=profile.max_session_s,
        ),
        client=client,
        record=state.voice_recorder,
    )


async def _pump(socket: WebSocket, voice: Session, runner: asyncio.Task[Any], state: Any) -> None:
    """Browser frames to the session until either side ends."""
    while not runner.done():
        receive = asyncio.create_task(socket.receive())
        done, _ = await asyncio.wait({receive, runner}, return_when=asyncio.FIRST_COMPLETED)
        if receive not in done:
            receive.cancel()
            return
        frame = receive.result()
        if frame["type"] == "websocket.disconnect":
            return
        if (data := frame.get("bytes")) is not None:
            if len(data) <= _MAX_AUDIO_FRAME and len(data) % 2 == 0:
                await voice.audio(data)
            continue
        try:
            message = json.loads(frame.get("text") or "")
        except json.JSONDecodeError:
            continue
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == "stop":
            return
        if kind == "mic_pause":
            await voice.mic_paused()
        elif kind == "shop_cart" and isinstance(message.get("token"), str):
            voice.shop_cart = message["token"][:1024]
        elif kind == "metric":
            _metric(voice, message, state)


def _metric(voice: Session, message: dict[str, Any], state: Any) -> None:
    """The browser's own timings for a turn (what the visitor heard), as reported."""
    try:
        metric = VoiceClientMetric.model_validate(
            {
                k: v
                for k, v in message.items()
                if k in VoiceClientMetric.model_fields and k not in ("kind", "schema_version")
            }
            | {
                "at": datetime.now(UTC),
                "connection_id": voice.connection_id,
                "session_id": voice.session_id or "",
            }
        )
    except ValidationError:
        return
    state.voice_recorder(metric)


async def _refuse(socket: WebSocket, client: _Socket, code: str) -> None:
    logger.info("voice refused", code=code)
    await client.message("error", code=code, retryable=code in ("voice_busy", "session_busy"))
    with contextlib.suppress(RuntimeError):
        await socket.close(code=1008)
