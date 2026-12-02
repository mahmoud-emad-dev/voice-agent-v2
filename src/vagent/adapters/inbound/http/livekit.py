"""Voice over WebRTC through a self-hosted LiveKit server, beside the voice WebSocket.

POST /api/v1/voice/livekit  (visitor token)  -> {url, token, room}

The visitor passes the same checks as for a voice ticket (`admit`, the Origin as for the
socket). The API then makes an opaque room, gives the browser a token for that room only
(join, publish its microphone, subscribe, send data; nothing that creates, lists or
administers rooms), and joins the room itself as the agent. The visitor's tenant, site and
session never travel through LiveKit: they stay with the task that hosts the room, so no
room metadata or participant attribute can claim them.

In the room the session is the same `VoiceSession` or `CascadeSession` as on the socket
(`serve`): the visitor's microphone track is its audio in, the agent's track its audio out,
and the socket's JSON messages ride as text on the topic "vagent" (browser -> agent: data
packets; agent -> browser: text streams, which carry messages of any size). Playback is the
agent's here, not the browser's: "hold" stops the agent's track, "release" goes on, and
"interrupted" drops what was not played yet.

The agent leaves when the visitor does, so the connection's slot is free at once.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import math
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, get_args

import structlog
from fastapi import APIRouter, HTTPException, Request, status
from livekit import rtc
from pydantic import BaseModel, ValidationError

from vagent.adapters.inbound.http.visitor import VisitorScope
from vagent.adapters.inbound.http.voice import (
    Ticket,
    TicketBody,
    admit,
    no_slot_for,
    same_visitor,
    serve,
    voice_ip,
)
from vagent.application.voice import VoiceClient
from vagent.config.settings import LiveKitSettings
from vagent.domain.delegation import VoiceExecutionMode
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site

logger = structlog.stdlib.get_logger("vagent.voice")

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])

TOPIC = "vagent"
_FRAME_MS = 20  # the agent's audio goes out in 20 ms frames
# Audio given to LiveKit ahead of time. WebRTC sends from this queue on its own thread, so it
# is what covers a busy event loop (this process also serves text, tools and the database):
# when the loop is late by more than the queue, the visitor hears a gap. A hold or cut clears
# it at once, so its size costs nothing there.
_QUEUE_MS = 1000
_GAP_S = 0.01  # a send this late after the queued audio ran out is a gap the visitor hears
_PAUSE_S = 1.0  # audio missing longer than this inside a turn is a pause (a tool), not a gap
# gemini-4-live delivers a reply about 1.1x faster than real time, in bursts up to ~0.6 s
# apart (measured 2026-11-21). A reply's start waits until this much
# is in hand (or this long), so the first bursts' jitter is not heard as a gap. Its first
# chunk is usually larger, so this rarely adds any delay.
_PREROLL_S = 0.2
_PREROLL_WAIT_S = 0.15
# Its chunks are not always whole 20 ms frames (some end 10 ms into one). The rest of a frame
# waits for the next chunk: padded with silence mid-reply it is a 10 ms hole and a click.
# Only the turn's end, or a wait this long (a stalled provider), pads it.
_TAIL_WAIT_S = 1.0
_MAX_DATA_PER_S = 50  # visitor data packets per second; WebRTC paces audio, not data
_MAX_PACKET = 16 * 1024  # bytes; control messages are far smaller


@dataclass(frozen=True)
class Room:
    """A room this process hosts, waiting for its visitor or live: it holds one slot."""

    scope: Scope  # the visitor it was made for
    ip: str  # the address that asked for it
    task: asyncio.Task[None]


class RoomAnswer(BaseModel):
    url: str
    token: str
    room: str


def access_token(key: str, secret: str, *, identity: str, room: str, ttl_s: int) -> str:
    """A LiveKit access token (a JWT signed with the API secret) for one room. A visitor
    publishes its microphone only; the agent publishes the reply's audio."""
    now = int(time.time())
    grant: dict[str, Any] = {
        "room": room,
        "roomJoin": True,
        "canPublish": True,
        "canSubscribe": True,
        "canPublishData": True,
        "canPublishSources": ["microphone"],
    }
    claims = {"iss": key, "sub": identity, "nbf": now - 5, "exp": now + ttl_s, "video": grant}

    def part(value: dict[str, Any]) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    signed = f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part(claims)}"
    signature = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    return f"{signed}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


@router.post(
    "/livekit",
    responses={
        401: {"description": "missing, invalid or expired visitor token"},
        403: {"description": "the page's origin is not one of the site's"},
        404: {"description": "voice is not offered on this site"},
        429: {"description": "a rate limit, the daily turn cap or the daily voice time"},
        503: {"description": "voice is busy or off, or this deployment has no LiveKit"},
    },
)
async def livekit_room(body: TicketBody, scope: VisitorScope, request: Request) -> RoomAnswer:
    state = request.app.state
    settings: LiveKitSettings = state.settings.livekit
    if not settings.ready:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, {"code": "voice_off"})
    await admit(scope, request)
    site: Site = state.sites[scope.site_id]
    if site.allowed_origins and request.headers.get("origin") not in site.allowed_origins:
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "origin_not_allowed"})
    rooms: dict[str, Room] = state.livekit_rooms
    # Rooms still waiting for their visitor hold a slot too, so a burst cannot pass the cap.
    ip = voice_ip(request)
    if no_slot_for(state, scope, ip):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, {"code": "voice_busy"})
    # One voice connection per visitor: a new room replaces the visitor's earlier one,
    # waiting or live, so one token never holds more than one slot. Replacing, not refusing,
    # keeps a reconnect after a drop immediate: LiveKit can take many seconds to notice that
    # the old visitor is gone. The old room's session still counts its time as it ends.
    for name, earlier in list(rooms.items()):
        if same_visitor(earlier.scope, scope):
            del rooms[name]
            earlier.task.cancel()
    room = settings.room_prefix + secrets.token_urlsafe(16)
    visitor = "v-" + secrets.token_urlsafe(9)
    key, secret = _keys(settings)
    task = asyncio.create_task(
        host_room(room, visitor, Ticket(scope, body.session_id, time.monotonic(), ip), state)
    )
    rooms[room] = Room(scope, ip, task)
    task.add_done_callback(lambda _: rooms.pop(room, None))
    token = access_token(key, secret, identity=visitor, room=room, ttl_s=settings.token_ttl_s)
    assert settings.browser_url  # ready
    return RoomAnswer(url=settings.browser_url, token=token, room=room)


def _keys(settings: LiveKitSettings) -> tuple[str, str]:
    assert settings.api_key and settings.api_secret  # ready
    return settings.api_key.get_secret_value(), settings.api_secret.get_secret_value()


async def host_room(room_name: str, visitor: str, found: Ticket, state: Any) -> None:
    """Join the room as the agent and serve the visitor's voice session there."""
    settings: LiveKitSettings = state.settings.livekit
    key, secret = _keys(settings)
    room = rtc.Room()
    client = RoomClient(room, visitor)
    opened = time.time()
    refused: str | None = None
    agent = access_token(key, secret, identity="agent", room=room_name, ttl_s=60)
    # The connect is never cancelled half way: once the native layer has connected a room it
    # waits for this SDK's "ready" reply, and a cancel between the two leaves it waiting
    # until it panics, which breaks LiveKit for every later room in the process. Its own
    # timeout bounds it; the join timeout below only stops waiting for it.
    options = rtc.RoomOptions(connect_timeout=settings.join_timeout_s)
    connecting = asyncio.ensure_future(room.connect(settings.url or "", agent, options))
    try:
        async with asyncio.timeout(settings.join_timeout_s):
            await asyncio.shield(connecting)
            start = await client.started
        try:
            page = PageState.model_validate(start["page"]) if start.get("page") else None
        except ValidationError:
            page = None
        cart = start.get("shop_cart") if isinstance(start.get("shop_cart"), str) else None
        asked = start.get("mode")
        mode = next((m for m in get_args(VoiceExecutionMode) if m == asked), None)
        refused = await serve(
            client, client.inbound(), found, page, cart, state, in_room=True, mode=mode
        )
    except TimeoutError:
        # Which step never came, for whoever reads the log: the visitor never joined; joined
        # but its data never reached the agent (start is resent, so this means the media
        # path, UDP or TCP to the LiveKit server, does not work from here); or the agent
        # itself never connected.
        joined = any(p.identity == visitor for p in room.remote_participants.values())
        refused = "no_start" if joined else "no_visitor"
        if not room.isconnected():
            refused = "agent_not_connected"
        logger.warning(
            "livekit room gave up waiting",
            room=room_name,
            refused=refused,
            visitor_track=client.heard_track,
            any_data=client.any_data,
        )
    except Exception:
        logger.exception("livekit room failed", room=room_name)
        refused = "error"
    finally:
        await client.close()
        with contextlib.suppress(BaseException):
            await connecting  # settles on its own (its timeout): see above
        with contextlib.suppress(Exception):
            await room.disconnect()
        # Per-room counters, to join with a resource sampler by time.
        logger.info(
            "livekit room closed",
            room=room_name,
            opened_at=round(opened, 3),
            closed_at=round(time.time(), 3),
            bytes_in=client.bytes_in,
            bytes_out=client.bytes_out,
            refused=refused,
            # Gaps in the reply's audio (see RoomClient._sent): the loop was late with audio it
            # had, or the provider had not sent the next audio yet.
            late_gaps=client.late_gaps,
            late_gap_ms=round(client.late_gap_s * 1000),
            starved_gaps=client.starved_gaps,
            starved_gap_ms=round(client.starved_gap_s * 1000),
        )


class RoomClient(VoiceClient):
    """The session's browser, as a LiveKit room: audio in from the visitor's microphone
    track, audio out on the agent's own track, messages over the room's data channel."""

    def __init__(self, room: rtc.Room, visitor: str) -> None:
        self._room = room
        self._visitor = visitor
        self.bytes_in = 0
        self.bytes_out = 0
        self.heard_track = False  # the visitor's microphone track reached the agent
        self.any_data = False  # any data packet from the visitor reached the agent
        self.late_gaps = self.starved_gaps = 0
        self.late_gap_s = self.starved_gap_s = 0.0
        self._runs_out: float | None = None  # when the audio given to LiveKit ends; None: no reply
        self._starved = False  # the player waited for the provider's audio since the last frame
        self._turn_done = False  # the provider's turn ended: no more audio comes for it
        self._reply_start = True  # the next audio begins a reply (pre-roll)
        loop = asyncio.get_running_loop()
        self.started: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._ready: asyncio.Future[tuple[int, int]] = loop.create_future()
        self._inbound: asyncio.Queue[bytes | dict[str, Any] | None] = asyncio.Queue()
        self._pending = bytearray()  # reply audio not yet given to LiveKit
        # The last frames given to LiveKit, at most what its queue holds: a hold clears that
        # queue, so the ones still queued go back to `_pending` and "release" resumes where
        # the visitor was instead of ~100 ms later.
        self._recent: deque[bytes] = deque(maxlen=_QUEUE_MS // _FRAME_MS)
        self._data_window = 0.0  # start of the current second of visitor data
        self._data_count = 0
        self._flooded = False
        self._held = False
        self._more = asyncio.Event()
        self._source: rtc.AudioSource | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        room.on("data_received", self._data)
        room.on("track_subscribed", self._track)
        room.on("participant_disconnected", self._left)
        room.on("disconnected", lambda *_: self._inbound.put_nowait(None))

    # ---- from the visitor -------------------------------------------------------------
    def _data(self, packet: rtc.DataPacket) -> None:
        if packet.participant is None or packet.participant.identity != self._visitor:
            return  # only the visitor this room was made for is heard
        self.any_data = True
        if packet.topic != TOPIC or len(packet.data) > _MAX_PACKET:
            return
        # A bound per room, so one tab cannot grow the API's memory through the queue.
        now = time.monotonic()
        if now - self._data_window >= 1.0:
            self._data_window, self._data_count = now, 0
        self._data_count += 1
        if self._data_count > _MAX_DATA_PER_S:
            if not self._flooded:
                self._flooded = True
                logger.warning("livekit data dropped over the rate", visitor=self._visitor)
            return
        try:
            message = json.loads(packet.data)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        if message.get("type") == "start":
            if not self.started.done():
                self.started.set_result(message)
        else:
            self._inbound.put_nowait(message)

    def _track(
        self, track: rtc.Track, _: rtc.RemoteTrackPublication, who: rtc.RemoteParticipant
    ) -> None:
        if who.identity == self._visitor and track.kind == rtc.TrackKind.KIND_AUDIO:
            self.heard_track = True
            self._spawn(self._listen(track))

    def _left(self, who: rtc.RemoteParticipant) -> None:
        if who.identity == self._visitor:
            self._inbound.put_nowait(None)  # the session ends now, not when the room empties

    async def _listen(self, track: rtc.Track) -> None:
        rate, _ = await self._ready  # the session says which rate it hears at
        stream = rtc.AudioStream(track, sample_rate=rate, num_channels=1, frame_size_ms=100)
        try:
            async for event in stream:
                pcm = bytes(event.frame.data)
                self.bytes_in += len(pcm)
                self._inbound.put_nowait(pcm)
        finally:
            await stream.aclose()

    async def inbound(self) -> AsyncIterator[bytes | dict[str, Any]]:
        while (item := await self._inbound.get()) is not None:
            yield item

    # ---- to the visitor (VoiceClient) ---------------------------------------------------
    async def audio(self, pcm: bytes) -> None:
        self._turn_done = False
        self._pending += pcm
        self._more.set()

    async def message(self, kind: str, **fields: Any) -> None:
        if kind == "ready":
            await self._open(int(fields["input_rate"]), int(fields["output_rate"]))
        elif kind == "hold":
            self._held = True
            self._requeue_unplayed()
            self._cut_queue()
        elif kind == "release":
            self._held = False
            self._more.set()
        elif kind == "turn_done":
            self._turn_done = self._reply_start = True
            self._more.set()
        elif kind in ("interrupted", "closed"):
            self._reply_start = True
            self._pending.clear()
            self._recent.clear()
            self._cut_queue()
        if kind in ("hold", "interrupted", "closed"):
            self._runs_out = None  # the queue was cleared: silence from here on is meant
        text = json.dumps({"type": kind, **fields}, ensure_ascii=False)
        self.bytes_out += len(text)
        with contextlib.suppress(Exception):  # the visitor may have left
            await self._room.local_participant.send_text(
                text, topic=TOPIC, destination_identities=[self._visitor]
            )

    async def _open(self, input_rate: int, output_rate: int) -> None:
        self._source = rtc.AudioSource(output_rate, 1, queue_size_ms=_QUEUE_MS)
        track = rtc.LocalAudioTrack.create_audio_track("agent", self._source)
        options = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        await self._room.local_participant.publish_track(track, options)
        self._spawn(self._play(output_rate))
        if not self._ready.done():
            self._ready.set_result((input_rate, output_rate))

    def _requeue_unplayed(self) -> None:
        if self._source is not None:
            queued = math.ceil(self._source.queued_duration * 1000 / _FRAME_MS)
            unplayed = list(self._recent)[-queued:] if queued > 0 else []
            self._pending[:0] = b"".join(unplayed)
        self._recent.clear()

    def _cut_queue(self) -> None:
        if self._source is not None:
            self._source.clear_queue()

    async def _play(self, rate: int) -> None:
        """The reply's audio to the agent's track in real time; LiveKit paces it."""
        size = rate * 2 * _FRAME_MS // 1000
        preroll = rate * 2 * _PREROLL_S
        assert self._source is not None
        while True:
            if self._held or not self._pending:
                self._starved = not self._held
                self._more.clear()
                await self._more.wait()
                continue
            if self._reply_start and not self._turn_done and len(self._pending) < preroll:
                enough = lambda: len(self._pending) >= preroll or self._held  # noqa: E731
                await self._wait_for(enough, _PREROLL_WAIT_S)
                if self._held:
                    continue
            if len(self._pending) < size:
                if not self._turn_done:
                    self._starved = True
                    whole = lambda: len(self._pending) >= size or self._turn_done or self._held  # noqa: E731
                    if await self._wait_for(whole, _TAIL_WAIT_S):
                        continue
                if self._held or not self._pending:
                    continue
                self._pending += bytes(size - len(self._pending))  # the reply's last frame
                continue
            frame = bytes(self._pending[:size])
            del self._pending[:size]
            self.bytes_out += size
            self._recent.append(frame)
            self._reply_start = False
            samples = size // 2
            self._sent(time.monotonic(), _FRAME_MS / 1000)
            await self._source.capture_frame(rtc.AudioFrame(frame, rate, 1, samples))

    async def _wait_for(self, done: Callable[[], bool], seconds: float) -> bool:
        """Wait for more audio (or a hold or the turn's end) until `done`; False: timed out."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not done():
                    self._more.clear()
                    await self._more.wait()
        return done()

    def _sent(self, now: float, seconds: float) -> None:
        """Count a gap when this frame comes after the queued audio ran out: the visitor heard
        silence (or WebRTC's concealment) in the middle of a reply."""
        if self._runs_out is not None and now - self._runs_out > _GAP_S:
            gap = now - self._runs_out
            if not self._starved:
                self.late_gaps += 1
                self.late_gap_s += gap
            elif gap < _PAUSE_S:
                self.starved_gaps += 1
                self.starved_gap_s += gap
        self._starved = False
        self._runs_out = max(now, self._runs_out or now) + seconds

    def _spawn(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._source is not None:
            with contextlib.suppress(Exception):
                await self._source.aclose()
