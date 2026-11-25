"""The agent's side of a LiveKit room (RoomClient): a hold keeps the audio LiveKit had not
sent yet, and the visitor's data packets are bounded. The room is faked."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from vagent.adapters.inbound.http.livekit import RoomClient


class FakeRoom:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.local_participant = SimpleNamespace(send_text=self._send)

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler

    async def _send(self, text: str, **_: Any) -> None:
        pass


class FakeSource:
    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.queued_duration = 0.0  # seconds of captured audio LiveKit has not sent yet

    async def capture_frame(self, frame: Any) -> None:
        self.frames.append(bytes(frame.data))
        await asyncio.sleep(0)

    def clear_queue(self) -> None:
        pass


def packet(identity: str, message: dict[str, Any]) -> Any:
    who = SimpleNamespace(identity=identity)
    return SimpleNamespace(participant=who, topic="vagent", data=json.dumps(message).encode())


@pytest.mark.anyio
async def test_a_hold_puts_the_audio_livekit_had_not_sent_back_for_the_release() -> None:
    room, source = FakeRoom(), FakeSource()
    client = RoomClient(room, "v-me")  # type: ignore[arg-type]
    client._source = source  # type: ignore[assignment]
    player = asyncio.create_task(client._play(1000))  # 20 ms frames of 40 bytes
    frames = [bytes([n]) * 40 for n in range(10)]
    await client.audio(b"".join(frames))
    await asyncio.sleep(0.01)
    assert source.frames == frames
    source.queued_duration = 0.06  # the last three frames were still in LiveKit's queue
    await client.message("hold")
    await client.message("release")
    await asyncio.sleep(0.01)
    assert source.frames == frames + frames[7:]  # resumed where the visitor was
    source.queued_duration = 0.0  # all sent: a later hold brings nothing back
    await client.message("hold")
    assert not client._pending
    player.cancel()
    await client.close()


@pytest.mark.anyio
async def test_a_chunk_that_ends_inside_a_frame_waits_for_the_next_one_not_for_silence() -> None:
    client = RoomClient(FakeRoom(), "v-me")  # type: ignore[arg-type]
    client._source = source = FakeSource()  # type: ignore[assignment]
    player = asyncio.create_task(client._play(1000))  # 20 ms frames of 40 bytes
    speech = bytes(range(1, 201))  # 5 frames of non-silent audio
    await client.audio(speech[:150])  # the provider's chunk ends 30 bytes into a frame
    await asyncio.sleep(0.25)  # past the pre-roll, the next chunk is late
    assert b"".join(source.frames) == speech[:120]  # the 30 bytes wait: no silence was added
    await client.audio(speech[150:190])
    await asyncio.sleep(0.01)
    assert b"".join(source.frames) == speech[:160]
    await client.message("turn_done")  # the reply ended: its last part is padded and sent
    await asyncio.sleep(0.01)
    assert b"".join(source.frames) == speech[:190] + bytes(10)
    player.cancel()
    await client.close()


@pytest.mark.anyio
async def test_a_reply_starts_once_a_little_audio_is_in_hand_or_soon_after() -> None:
    client = RoomClient(FakeRoom(), "v-me")  # type: ignore[arg-type]
    client._source = source = FakeSource()  # type: ignore[assignment]
    player = asyncio.create_task(client._play(1000))
    await client.audio(bytes(range(1, 201)))  # 100 ms: under the 200 ms pre-roll
    await asyncio.sleep(0.05)
    assert source.frames == []  # its next chunk may follow at once
    await asyncio.sleep(0.15)  # it did not: the reply starts anyway
    assert len(source.frames) == 5
    player.cancel()
    await client.close()


@pytest.mark.anyio
async def test_visitor_data_beyond_the_rate_or_size_bound_is_dropped() -> None:
    room = FakeRoom()
    client = RoomClient(room, "v-me")  # type: ignore[arg-type]
    send = room.handlers["data_received"]
    for _ in range(80):  # a flood within one second
        send(packet("v-me", {"type": "mic_pause"}))
    client._data_window -= 1.0  # a second later the visitor is heard again
    send(packet("v-me", {"type": "mic_resume"}))
    send(packet("v-me", {"type": "mic_pause", "pad": "x" * 17_000}))  # too large
    room.handlers["participant_disconnected"](SimpleNamespace(identity="v-me"))
    heard = [item async for item in client.inbound()]
    assert heard == [{"type": "mic_pause"}] * 50 + [{"type": "mic_resume"}]


class JoinedRoom(FakeRoom):
    """A room the agent connects to and the visitor joins, but no data of theirs arrives
    (as when the media path to the LiveKit server is blocked)."""

    def __init__(self, visitor: str | None) -> None:
        super().__init__()
        who = {"p": SimpleNamespace(identity=visitor)} if visitor else {}
        self.remote_participants = who

    async def connect(self, url: str, token: str, options: Any = None) -> None:
        pass

    def isconnected(self) -> bool:
        return True

    async def disconnect(self) -> None:
        pass


@pytest.mark.anyio
@pytest.mark.parametrize(("visitor", "reason"), [("v-me", "no_start"), (None, "no_visitor")])
async def test_a_room_that_never_hears_start_says_which_step_was_missing(
    monkeypatch: pytest.MonkeyPatch, visitor: str | None, reason: str
) -> None:
    from livekit import rtc

    from vagent.adapters.inbound.http import livekit

    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(rtc, "Room", lambda: JoinedRoom(visitor))
    monkeypatch.setattr(livekit.logger, "warning", lambda event, **f: logged.append(f))
    monkeypatch.setattr(livekit.logger, "info", lambda event, **f: logged.append(f))
    settings = SimpleNamespace(
        livekit=SimpleNamespace(
            url="ws://lk",
            api_key=SimpleNamespace(get_secret_value=lambda: "k"),
            api_secret=SimpleNamespace(get_secret_value=lambda: "s"),
            join_timeout_s=0.2,
        )
    )
    await livekit.host_room("dev-x", "v-me", None, SimpleNamespace(settings=settings))  # type: ignore[arg-type]
    assert logged[0]["refused"] == reason and logged[0]["any_data"] is False
    assert logged[-1]["refused"] == reason  # the room's closing record says it too


class SlowRoom(JoinedRoom):
    """A connect that takes longer than the join timeout."""

    def __init__(self) -> None:
        super().__init__(None)
        self.events: list[str] = []

    async def connect(self, url: str, token: str, options: Any = None) -> None:
        try:
            await asyncio.sleep(0.4)
            self.events.append("connected")
        except asyncio.CancelledError:
            self.events.append("cancelled")
            raise

    async def disconnect(self) -> None:
        self.events.append("disconnected")


@pytest.mark.anyio
async def test_a_slow_connect_is_never_cancelled_half_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelling a connect after the native layer connected the room leaves it waiting for
    the SDK until it panics, which breaks LiveKit for every later room in the process."""
    from livekit import rtc

    from vagent.adapters.inbound.http import livekit

    room = SlowRoom()
    monkeypatch.setattr(rtc, "Room", lambda: room)
    settings = SimpleNamespace(
        livekit=SimpleNamespace(
            url="ws://lk",
            api_key=SimpleNamespace(get_secret_value=lambda: "k"),
            api_secret=SimpleNamespace(get_secret_value=lambda: "s"),
            join_timeout_s=0.1,
        )
    )
    await livekit.host_room("dev-x", "v-me", None, SimpleNamespace(settings=settings))  # type: ignore[arg-type]
    assert room.events == ["connected", "disconnected"]  # waited for, then left


@pytest.mark.anyio
async def test_gaps_in_a_reply_are_counted_by_their_cause() -> None:
    """Silence the visitor hears inside a reply: the loop late with audio it had (ours to
    fix), or the provider's audio not there yet; a long wait (a tool) is a pause."""
    client = RoomClient(FakeRoom(), "v-me")  # type: ignore[arg-type]
    client._sent(10.0, 0.02)
    client._sent(10.0, 0.02)  # sent ahead: queued until 10.04
    client._sent(10.1, 0.02)  # 60 ms after it ran out, with audio in hand
    assert (client.late_gaps, round(client.late_gap_s, 3)) == (1, 0.06)
    client._starved = True
    client._sent(10.3, 0.02)  # the provider's next audio came late
    client._starved = True
    client._sent(12.0, 0.02)  # a tool ran: a pause, not a gap
    assert (client.late_gaps, client.starved_gaps, round(client.starved_gap_s, 2)) == (1, 1, 0.18)
    await client.message("interrupted")  # the queue was cut: what follows starts afresh
    client._sent(20.0, 0.02)
    assert (client.late_gaps, client.starved_gaps) == (1, 1)
