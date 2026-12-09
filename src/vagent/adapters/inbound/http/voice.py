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
configured (`voice_lane`), and stays on it. Both lanes speak the same browser protocol. A
lane whose provider just failed a session is passed over for a minute when the other can
serve: the visitor whose session it ended presses again and is served there.

Frames after start. Browser -> server: binary = microphone audio (16-bit mono PCM at the
`input_rate` the server announced); JSON `{"type": "mic_pause"}`, `{"type": "stop"}`,
`{"type": "shop_cart", "token": ...}`, `{"type": "metric", ...}` (the browser's own timings),
`{"type": "drained"}` (the agent's audio finished playing), `{"type": "ping"}` (answered with
`pong`: the browser's check that the link is alive), `{"type": "card", ...}` (the
visitor answered a card), `{"type": "page", "page": ...}`
(the visitor's page changed while voice is on).
Server -> browser: binary = model audio (16-bit mono PCM at `output_rate`); JSON `ready`,
`state`, `heard`, `said`, `tool`, `ui`, `interrupted`, `turn_done`, `error`, `closed`, `pong`; in a
demonstration deployment also `execution`, the path a delegated request took.
"""

import asyncio
import contextlib
import json
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vagent.adapters.inbound.http.limits import client_ip, limit_turn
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
from vagent.application.voice import MAX_TYPED_CHARS, VoiceClient, VoiceSession
from vagent.config.settings import VoiceSettings
from vagent.domain.delegation import VoiceExecutionMode
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site, VoiceProfile
from vagent.domain.turns import TurnRequest, UIAck
from vagent.observability.measurement import VoiceClientMetric

logger = structlog.stdlib.get_logger("vagent.voice")

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])

_SESSION_ID = r"^[A-Za-z0-9_-]{16,64}$"
_MAX_AUDIO_FRAME = 32000  # one second of 16 kHz audio; the widget sends 100 ms frames

Lane = Literal["native", "cascade"]
LANE_REST_S = 60.0
# A visitor's earlier connection that a new one replaces gets this long to end and store its
# last turn before the new one reads the conversation (bounded: a stuck one cannot hold it).
REPLACE_WAIT_S = 3.0
Session = VoiceSession | CascadeSession


def offers_voice(site: Site, state: Any) -> bool:
    """Whether this deployment offers voice on this site at all: it has a voice profile and
    the deployment names it (D-089). A site that does not is refused like one without voice."""
    return site.voice is not None and site.site_id in state.settings.voice.sites


def voice_lane(site: Site, state: Any) -> Lane | None:
    """The lane a new session of this site starts on: its own lane if this deployment can
    run it, else its fallback lane if it can; None when voice cannot start at all."""
    profile = site.voice
    if profile is None or not offers_voice(site, state):
        return None
    runs: list[Lane] = []
    for lane in (profile.lane, profile.fallback_lane):
        if lane == "native" and state.voice_port is not None:
            runs.append("native")
        if lane == "cascade" and state.stt_port is not None and state.tts_port is not None:
            runs.append("cascade")
    now = time.monotonic()
    rested = [lane for lane in runs if state.voice_lane_rests.get(lane, 0) <= now]
    # With nowhere else to go the failed lane is tried again: it may be back.
    return next(iter(rested or runs), None)


@dataclass(frozen=True)
class Live:
    """A running voice session: whose it is, since when, and whether a LiveKit room hosts
    it (the room then holds its slot, so the session itself does not count again)."""

    session: Session
    scope: Scope
    ip: str  # the address that asked for it
    opened: float  # time.monotonic()
    in_room: bool
    ended: asyncio.Event = field(default_factory=asyncio.Event)  # its last turn is stored


def same_visitor(a: Scope, b: Scope) -> bool:
    return a.visitor_id is not None and a == b


def voice_ip(request: Request) -> str:
    settings = request.app.state.settings
    return client_ip(request, settings.http.trusted_proxies, settings.http.client_ip_header)


def no_slot_for(state: Any, scope: Scope, ip: str) -> bool:
    """Whether a new voice connection of this visitor from this address must wait.

    Held slots: each LiveKit room (waiting or live) once, and each socket session. The
    visitor's own do not count: its new connection replaces them (one per visitor). One
    address may hold only `max_connections_per_ip` of them, as a visitor costs nothing to
    make (a bootstrap) and one address could otherwise take every slot in seconds; one site
    of a shared deployment only `max_connections_per_site`."""
    held: list[Any] = list(state.livekit_rooms.values())
    held += [live for live in state.voice_sessions.values() if not live.in_room]
    others = [one for one in held if not same_visitor(one.scope, scope)]
    voice: VoiceSettings = state.settings.voice
    on_site = sum(
        (one.scope.tenant_id, one.scope.site_id) == (scope.tenant_id, scope.site_id)
        for one in others
    )
    return (
        len(others) >= voice.max_connections
        or on_site >= (voice.max_connections_per_site or voice.max_connections)
        or sum(one.ip == ip for one in others) >= voice.max_connections_per_ip
    )


@dataclass(frozen=True)
class Ticket:
    scope: Scope
    session_id: str | None
    expires: float
    ip: str  # the address the ticket was issued to; its connection counts there


class VoiceTickets:
    """Single-use tickets in this process (one worker per deployment)."""

    def __init__(self, ttl_s: float) -> None:
        self._ttl = ttl_s
        self._tickets: dict[str, Ticket] = {}

    def issue(self, scope: Scope, session_id: str | None, ip: str) -> str:
        now = time.monotonic()
        self._tickets = {k: t for k, t in self._tickets.items() if t.expires > now}
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = Ticket(scope, session_id, now + self._ttl, ip)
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
    await admit(scope, request)
    tickets: VoiceTickets = request.app.state.voice_tickets
    return TicketAnswer(
        ticket=tickets.issue(scope, body.session_id, voice_ip(request)),
        expires_in_s=request.app.state.settings.voice.ticket_ttl_s,
        path="/api/v1/voice/ws",
    )


async def admit(scope: Scope, request: Request) -> None:
    """The checks before a visitor may open voice, whatever the transport: the site offers
    it here, a lane can start, and the limits and daily minutes allow one more connection."""
    state = request.app.state
    site: Site = state.sites[scope.site_id]
    if not offers_voice(site, state):
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "voice_unavailable"})
    if voice_lane(site, state) is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, {"code": "voice_off"})
    limit_turn(request, scope.site_id)  # a voice connection counts as a turn for the limits
    usage: VoiceUsageStore = state.voice_usage
    mine, site_total = await usage.today(scope)
    # Sessions still running are counted only when they end: add their time so far, or
    # parallel sessions could each pass the check and overrun the cap together.
    now = time.monotonic()
    running = [
        s
        for s in state.voice_sessions.values()
        if (s.scope.tenant_id, s.scope.site_id) == (scope.tenant_id, scope.site_id)
    ]
    site_total += round(sum(now - s.opened for s in running))
    mine += round(sum(now - s.opened for s in running if same_visitor(s.scope, scope)))
    settings = state.settings.voice
    if mine >= settings.visitor_daily_s or site_total >= settings.site_daily_s:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, {"code": "voice_daily_cap"})


class StartFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^start$")
    ticket: str = Field(min_length=10, max_length=100)
    page: PageState | None = None
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)
    # The execution mode this connection asks for: used only where the deployment is a
    # demonstration (execution.demo), ignored elsewhere.
    mode: VoiceExecutionMode | None = None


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
    if found is None or site is None or voice_lane(site, state) is None:
        await _refuse(socket, client, "invalid_ticket")
        return
    origin = socket.headers.get("origin")
    if site.allowed_origins and origin not in site.allowed_origins:
        await _refuse(socket, client, "origin_not_allowed")
        return
    refused: str | None = "error"
    try:
        refused = await serve(
            client, _frames(socket), found, start.page, start.shop_cart, state, mode=start.mode
        )
    finally:
        if refused:
            logger.info("voice refused", code=refused)
        with contextlib.suppress(RuntimeError):
            await socket.close(code=1008 if refused else 1000)


async def serve(
    client: VoiceClient,
    inbound: AsyncIterator[bytes | dict[str, Any]],
    found: Ticket,
    page: PageState | None,
    shop_cart: str | None,
    state: Any,
    *,
    in_room: bool = False,
    mode: VoiceExecutionMode | None = None,
) -> str | None:
    """One voice connection, whatever carries it: start the session, run it while the
    browser sends audio and control messages, and count its minutes. Returns the code it
    was refused with (already sent to the browser), else None. `in_room`: a LiveKit room
    hosts it, and that room already holds its slot."""
    site: Site = state.sites[found.scope.site_id]
    lane = voice_lane(site, state)
    if site.voice is None or lane is None:  # the deployment changed since the ticket
        return await _refused(client, "invalid_ticket")
    sessions: dict[str, Live] = state.voice_sessions
    request = TurnRequest(
        site_id=site.site_id,
        visitor_id=found.scope.visitor_id,
        session_id=found.session_id,
        message="voice",
        page=page,
        shop_cart=shop_cart,
    )
    # One voice connection per visitor, and never two voice writers on a conversation: a
    # reconnecting browser (or a second tab) replaces the earlier connection. It is stopped
    # before this one reads the conversation: after a dead link (a phone that changed
    # network) the server may not have seen the old one close, and its turn under way must
    # be stored first, or the model behind this connection would not know it.
    replaced = [
        earlier
        for key, earlier in sessions.items()
        if key == found.session_id or same_visitor(earlier.scope, found.scope)
    ]
    for earlier in replaced:
        earlier.session.stop("superseded")
    if replaced:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(REPLACE_WAIT_S):
                for earlier in replaced:
                    await earlier.ended.wait()
    voice = _session(lane, site.voice, request, client, state, mode)
    try:
        await voice.begin()
    except UnknownSession, UnknownSite, UnknownVisitor:
        return await _refused(client, "unknown_session")
    except SessionBusy:
        return await _refused(client, "session_busy")
    except StateUnavailable:
        return await _refused(client, "state_unavailable")
    session_id = voice.session_id or ""
    scope = found.scope
    # Counted after begin() and with no await before registering, so concurrent starts
    # cannot pass the cap together; the visitor's own connections it replaces do not count.
    if not in_room and no_slot_for(state, scope, found.ip):
        return await _refused(client, "voice_busy")
    # One that started meanwhile (a second tab racing this one) is replaced too.
    for key, earlier in sessions.items():
        if key == session_id or same_visitor(earlier.scope, scope):
            earlier.session.stop("superseded")
    live = sessions[session_id] = Live(voice, scope, found.ip, time.monotonic(), in_room)
    runner = asyncio.create_task(voice.run())
    try:
        await _pump(inbound, voice, runner, state, client)
    finally:
        voice.stop("visitor")
        try:
            if await runner == "provider_error":
                state.voice_lane_rests[lane] = time.monotonic() + LANE_REST_S
                logger.warning("voice lane failed", lane=lane, site_id=site.site_id)
        finally:
            # Counted before the slot is freed, so the call's time is never missing from
            # both the live sessions and the store (admit adds the two); freed whatever the
            # write does, as a failed write must never keep a slot until restart. Shielded:
            # a room replaced by its visitor's next one is cancelled, maybe while counting.
            seconds = round(time.monotonic() - live.opened)
            try:
                with contextlib.suppress(StateUnavailable):  # a lost count must not break the close
                    await asyncio.shield(state.voice_usage.add(scope, seconds))
            finally:
                if sessions.get(session_id) is live:
                    del sessions[session_id]
                live.ended.set()
    return None


def _session(
    lane: Lane,
    profile: VoiceProfile,
    request: TurnRequest,
    client: VoiceClient,
    state: Any,
    mode: VoiceExecutionMode | None,
) -> Session:
    demo: bool = state.settings.execution.demo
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
            mode=mode if demo else None,
            demo=demo,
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


async def _frames(socket: WebSocket) -> AsyncIterator[bytes | dict[str, Any]]:
    """The socket's frames: binary audio as bytes, JSON control messages as dicts."""
    while True:
        frame = await socket.receive()
        if frame["type"] == "websocket.disconnect":
            return
        if (data := frame.get("bytes")) is not None:
            yield data
            continue
        try:
            message = json.loads(frame.get("text") or "")
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            yield message


async def _pump(
    inbound: AsyncIterator[bytes | dict[str, Any]],
    voice: Session,
    runner: asyncio.Task[Any],
    state: Any,
    client: VoiceClient,
) -> None:
    """Browser audio and control messages to the session until either side ends."""
    frames = aiter(inbound)
    while not runner.done():
        receive = asyncio.ensure_future(anext(frames, None))
        done, _ = await asyncio.wait({receive, runner}, return_when=asyncio.FIRST_COMPLETED)
        if receive not in done:
            receive.cancel()
            return
        item = receive.result()
        if item is None:
            return
        if isinstance(item, bytes):
            if len(item) <= _MAX_AUDIO_FRAME and len(item) % 2 == 0:
                await voice.audio(item)
            continue
        kind = item.get("type")
        if kind == "stop":
            return
        if kind == "ping":
            # The browser's liveness check: on a dead link (a phone that changed network)
            # neither side sees a close, so the widget asks and reconnects without an answer.
            await client.message("pong")
            continue
        if kind == "mic_pause":
            await voice.mic_paused()
        elif kind == "drained":
            voice.played_out()
        elif kind == "shop_cart" and isinstance(item.get("token"), str):
            voice.shop_cart = item["token"][:1024]
        elif kind == "metric":
            _metric(voice, item, state)
        elif kind == "card" and isinstance(voice, VoiceSession):
            # Only which card was answered: what became of it is read from our own records.
            card, card_id = item.get("card"), item.get("id")
            if card in ("return", "cart") and isinstance(card_id, str) and len(card_id) <= 64:
                await voice.card_decided(card, card_id)
        elif kind == "ui_failed" and isinstance(voice, VoiceSession):
            # The page refused commands of this call: the model must not keep saying they
            # appeared. The visitor's own browser speaks only of its own page.
            try:
                acks = [UIAck.model_validate(a) for a in item.get("acks", [])[:5]]
            except ValidationError, TypeError:
                continue
            await voice.ui_failed(acks)
        elif kind == "text" and isinstance(item.get("text"), str):
            # Typed while voice is on (the widget sends it only after "ready" said typed).
            await voice.typed(item["text"][:MAX_TYPED_CHARS])
        elif kind == "page" and isinstance(item.get("page"), dict):
            # The widget moved the page (a navigation the agent asked for, or the visitor's
            # own): later spoken turns see it. Untrusted description, validated like a turn's.
            try:
                page = PageState.model_validate(item["page"])
            except ValidationError:
                continue
            await voice.page_changed(page)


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


async def _refused(client: VoiceClient, code: str) -> str:
    await client.message("error", code=code, retryable=code in ("voice_busy", "session_busy"))
    return code


async def _refuse(socket: WebSocket, client: _Socket, code: str) -> None:
    logger.info("voice refused", code=code)
    await _refused(client, code)
    with contextlib.suppress(RuntimeError):
        await socket.close(code=1008)
