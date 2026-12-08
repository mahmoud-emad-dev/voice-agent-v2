"""The widget's application socket: one WebSocket per open widget for text turns, their
page-command acks, cancellation and a heartbeat. The same turns as POST /turns/stream (SSE
stays, as the fallback): both go through `turns.run_turn`, so TurnService, limits, error
codes and the client-turn ledger are shared. Audio never travels here (voice keeps its own
socket or LiveKit room).

POST /api/v1/widget/tickets  (visitor token)  -> {ticket, expires_in_s, path}
WS   /api/v1/widget/ws        first frame {"type": "hello", "v": 1, "ticket": ...}

Authentication as the voice socket's (voice.py): browsers cannot put the visitor token in a
WebSocket header, and it must not ride in a URL, so a single-use ticket bound to the
token's scope travels in the first frame; the socket's Origin is checked against the
site's allowed origins, as its bootstrap is. The visitor token is never sent here.

Frames (JSON text only; binary is refused). Every frame carries "type"; turn frames carry
the widget's "id" (client_turn_id) and the server numbers each turn's frames with "n" (not
"seq": ui_commands already has its own "seq", the order of its command batches).
  browser -> server
    {"type":"ping","t":<ms>}                      -> {"type":"pong","t":<same>}
    {"type":"turn","id","message","session_id"?,"page"?,"shop_cart"?}
                                                  -> {"type":"accepted","id"} or
                                                     {"type":"rejected","id","code","status","retry_after_s"?}
                                                     then the turn's events, each with "id","n"
    {"type":"cancel","id"}                        stops that turn (nothing is stored)
    {"type":"ack","turn_id","session_id","acks"}  the page commands' outcome (as ui-acks)
  server -> browser
    {"type":"ready","v":1,"heartbeat_s","max_frame"}  after hello
    {"type":"error","code"}                          a frame it could not use (bad_frame,
                                                     unknown_type, too_large, turn_busy...)
The server closes a socket that sends nothing for `IDLE_S` (the widget pings every
`HEARTBEAT_S` while it is open), one that sends `MAX_BAD` bad frames, and one too slow to
take its turn's events (`QUEUE_MAX` waiting: that turn is cancelled first).
"""

import asyncio
import contextlib
import json
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from vagent.adapters.inbound.http.limits import client_ip, limit_turn
from vagent.adapters.inbound.http.turn_ledger import CLIENT_TURN_ID
from vagent.adapters.inbound.http.turns import (
    _SESSION_ID,
    begin_client_turn,
    forget_client_turn,
    replay,
    run_turn,
)
from vagent.adapters.inbound.http.visitor import VisitorScope
from vagent.adapters.inbound.http.voice import Ticket, VoiceTickets
from vagent.application.ports import UnknownSession
from vagent.application.turn_service import TurnService
from vagent.domain.page import PageState
from vagent.domain.turns import MAX_MESSAGE_CHARS, TurnEvent, TurnRequest, UIAck, UIAckRequest

logger = structlog.stdlib.get_logger("vagent.socket")

router = APIRouter(prefix="/api/v1/widget", tags=["widget"])

PROTOCOL = 1
HEARTBEAT_S = 25  # under the 100 s idle cut of the tunnel in front, with room to spare
IDLE_S = 75  # three missed pings
MAX_FRAME = 64 * 1024  # a turn with a full page state is a few KB
MAX_BAD = 5
QUEUE_MAX = 512  # a turn's events waiting for a slow socket


class TicketAnswer(BaseModel):
    ticket: str
    expires_in_s: int
    path: str


@router.post(
    "/tickets", responses={401: {"description": "missing, invalid or expired visitor token"}}
)
async def socket_ticket(scope: VisitorScope, request: Request) -> TicketAnswer:
    settings = request.app.state.settings
    tickets: VoiceTickets = request.app.state.socket_tickets
    ip = client_ip(request, settings.http.trusted_proxies, settings.http.client_ip_header)
    return TicketAnswer(
        ticket=tickets.issue(scope, None, ip),
        expires_in_s=settings.voice.ticket_ttl_s,
        path="/api/v1/widget/ws",
    )


class Hello(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^hello$")
    v: int = Field(ge=1, le=PROTOCOL)
    ticket: str = Field(min_length=10, max_length=100)


class TurnFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^turn$")
    id: str = Field(pattern=CLIENT_TURN_ID)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    session_id: str | None = Field(default=None, pattern=_SESSION_ID)
    page: PageState | None = None
    shop_cart: str | None = Field(default=None, max_length=1024, repr=False)


class AckFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^ack$")
    turn_id: str = Field(pattern=r"^[a-f0-9]{16}$")
    session_id: str = Field(pattern=_SESSION_ID)
    acks: list[UIAck] = Field(min_length=1, max_length=20)


class Connection:
    """One browser's socket after hello: sends frames one at a time, runs one turn."""

    def __init__(self, socket: WebSocket, ticket: Ticket) -> None:
        self.socket = socket
        self.scope = ticket.scope
        self.state = socket.app.state
        self.lock = asyncio.Lock()
        self.turn: asyncio.Task[None] | None = None
        self.turn_id: str | None = None  # the client id of the running turn

    async def send(self, kind: str, **fields: Any) -> None:
        text = json.dumps({"type": kind, **fields}, ensure_ascii=False)
        async with self.lock:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                await self.socket.send_text(text)

    async def start_turn(self, frame: TurnFrame) -> None:
        if self.turn is not None and not self.turn.done():
            await self.send("rejected", id=frame.id, code="turn_busy", status=409)
            return
        held = begin_client_turn(self.state.turn_ledger, self.scope, frame.id)
        if held is not None:  # seen before: its stored outcome, no slot, no model call
            await self.send("accepted", id=frame.id, replayed=True)
            for n, event in enumerate(replay(held)):
                await self.send_event(frame.id, n, event)
            return
        try:
            self.state.turn_slots.take()
        except HTTPException as refused:
            forget_client_turn(self.state.turn_ledger, self.scope, frame.id)
            await self.reject(frame.id, refused)
            return
        try:
            limit_turn(self.socket, self.scope.site_id)  # type: ignore[arg-type]  # same headers and peer
        except HTTPException as refused:
            self.state.turn_slots.free()
            forget_client_turn(self.state.turn_ledger, self.scope, frame.id)
            await self.reject(frame.id, refused)
            return
        await self.send("accepted", id=frame.id)
        self.turn_id = frame.id
        self.turn = asyncio.create_task(self.run_turn(frame))
        self.turn.add_done_callback(lambda _: self.state.turn_slots.free())

    async def reject(self, client_id: str, refused: HTTPException) -> None:
        detail: dict[str, Any] = refused.detail if isinstance(refused.detail, dict) else {}
        await self.send(
            "rejected",
            id=client_id,
            code=detail.get("code", "refused"),
            status=refused.status_code,
            retry_after_s=detail.get("retry_after_s"),
        )

    async def run_turn(self, frame: TurnFrame) -> None:
        queue: asyncio.Queue[TurnEvent | None] = asyncio.Queue(maxsize=QUEUE_MAX)
        request = TurnRequest(
            site_id=self.scope.site_id,
            visitor_id=self.scope.visitor_id,
            session_id=frame.session_id,
            message=frame.message,
            page=frame.page,
            shop_cart=frame.shop_cart,
        )
        current = asyncio.current_task()

        def emit(event: TurnEvent) -> None:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # the browser is not reading: stop this turn
                logger.warning("socket too slow: turn cancelled")
                if current is not None:
                    current.cancel()

        async def writer() -> None:
            n = 0
            try:
                while (event := await queue.get()) is not None:
                    await self.send_event(frame.id, n, event)
                    n += 1
            except Exception:  # an event that cannot be sent: end the turn, never hang it
                logger.exception("socket send failed: turn cancelled")
                if current is not None:
                    current.cancel()
                raise

        sender = asyncio.create_task(writer())
        try:
            await run_turn(self.state, self.scope, request, frame.id, emit)
        finally:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)
            if current is not None and current.cancelling():
                sender.cancel()
            else:
                with contextlib.suppress(asyncio.CancelledError):
                    await sender

    async def send_event(self, client_id: str, n: int, event: TurnEvent) -> None:
        body = event.model_dump(mode="json", exclude={"type"})
        await self.send(event.type, **body, id=client_id, n=n)  # no event has "id" or "n"

    def cancel(self, client_id: str) -> None:
        if self.turn is not None and not self.turn.done() and self.turn_id == client_id:
            self.turn.cancel()

    async def ack(self, frame: AckFrame) -> None:
        service: TurnService = self.state.turn_service
        acks = UIAckRequest(site_id=self.scope.site_id, visitor_id=self.scope.visitor_id,
                            session_id=frame.session_id, acks=frame.acks)  # fmt: skip
        with contextlib.suppress(UnknownSession):
            await service.record_ui_acks(frame.turn_id, acks)

    def close(self) -> None:
        if self.turn is not None and not self.turn.done():
            self.turn.cancel()  # the browser left: stop the turn (nothing is stored)


@router.websocket("/ws")
async def widget_socket(socket: WebSocket) -> None:
    state = socket.app.state
    await socket.accept()
    try:
        async with asyncio.timeout(10):
            hello = Hello.model_validate_json(await socket.receive_text())
    except TimeoutError, ValidationError, WebSocketDisconnect, KeyError:
        await _close(socket, "bad_hello")
        return
    found: Ticket | None = state.socket_tickets.redeem(hello.ticket)
    site = state.sites.get(found.scope.site_id) if found else None
    if found is None or site is None or site.tenant_id != found.scope.tenant_id:
        await _close(socket, "invalid_ticket")
        return
    if site.allowed_origins and socket.headers.get("origin") not in site.allowed_origins:
        await _close(socket, "origin_not_allowed")
        return
    conn = Connection(socket, found)
    await conn.send("ready", v=PROTOCOL, heartbeat_s=HEARTBEAT_S, max_frame=MAX_FRAME)
    bad = 0
    try:
        while bad < MAX_BAD:
            async with asyncio.timeout(IDLE_S):
                message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                break
            text = message.get("text")
            if text is None:  # binary: never on this socket
                bad += 1
                await conn.send("error", code="binary_not_allowed")
                continue
            if len(text) > MAX_FRAME:
                bad += 1
                await conn.send("error", code="too_large")
                continue
            bad += await _dispatch(conn, text)
    except TimeoutError:
        logger.info("widget socket idle: closed")
    except WebSocketDisconnect:
        pass
    finally:
        conn.close()
        with contextlib.suppress(RuntimeError):
            await socket.close(code=1008 if bad >= MAX_BAD else 1000)


async def _dispatch(conn: Connection, text: str) -> int:
    """Route one frame; returns 1 when it was bad (counted towards closing), else 0."""
    try:
        frame = json.loads(text)
        kind = frame["type"] if isinstance(frame, dict) else None
    except ValueError, KeyError:
        await conn.send("error", code="bad_frame")
        return 1
    try:
        if kind == "ping":
            await conn.send("pong", t=frame.get("t"))
        elif kind == "turn":
            await conn.start_turn(TurnFrame.model_validate(frame))
        elif kind == "cancel":
            conn.cancel(str(frame.get("id", "")))
        elif kind == "ack":
            await conn.ack(AckFrame.model_validate(frame))
        else:
            await conn.send("error", code="unknown_type", got=str(kind)[:40])
            return 1
    except ValidationError:
        await conn.send("error", code="bad_frame", got=str(kind)[:40], id=frame.get("id"))
        return 1
    return 0


async def _close(socket: WebSocket, code: str) -> None:
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await socket.send_text(json.dumps({"type": "closed", "code": code}))
        await socket.close(code=1008)
