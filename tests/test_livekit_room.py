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
