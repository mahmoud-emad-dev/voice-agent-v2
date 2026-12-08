"""A RealtimeVoicePort for tests: each connection is driven by the test.

The test waits for a connection (`await port.connection()`), pushes provider events into it
(`conn.emit(...)`), ends it with an error (`conn.fail(...)`), and reads what the application
sent: setups, audio, tool replies. Opening can be made to fail (`port.refuse(error)`).
"""

import asyncio
from collections.abc import AsyncIterator, Sequence

from vagent.application.ports import ModelError, ToolReply
from vagent.application.realtime import RealtimeEvent, VoiceSetup


class FakeConnection:
    input_rate = 16000
    output_rate = 24000

    def __init__(self, setup: VoiceSetup) -> None:
        self.setup = setup
        self.audio: list[bytes] = []
        self.audio_ends = 0
        self.audio_arrived = asyncio.Event()
        self.replies: list[ToolReply] = []
        self.replied = asyncio.Event()
        self.notes: list[str] = []
        self.context: list[str] = []  # added without a reply (add_context)
        self.context_added = asyncio.Event()
        self.closed = False
        self._events: asyncio.Queue[RealtimeEvent | ModelError | None] = asyncio.Queue()

    def emit(self, *events: RealtimeEvent) -> None:
        for event in events:
            self._events.put_nowait(event)

    def fail(self, error: ModelError) -> None:
        self._events.put_nowait(error)

    def end(self) -> None:
        self._events.put_nowait(None)

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.append(pcm)
        self.audio_arrived.set()

    async def end_audio(self) -> None:
        self.audio_ends += 1

    async def send_tool_replies(self, replies: Sequence[ToolReply]) -> None:
        self.replies.extend(replies)
        self.replied.set()

    async def send_note(self, text: str) -> None:
        self.notes.append(text)
        self.replied.set()

    async def add_context(self, text: str) -> None:
        self.context.append(text)
        self.context_added.set()

    async def events(self) -> AsyncIterator[RealtimeEvent]:
        while (event := await self._events.get()) is not None:
            if isinstance(event, ModelError):
                raise event
            yield event

    async def close(self) -> None:
        self.closed = True
        self._events.put_nowait(None)


class FakeVoice:
    protocol = "fake"

    def __init__(self) -> None:
        self.connections: list[FakeConnection] = []
        self._refusals: list[ModelError] = []
        self._opened: asyncio.Queue[FakeConnection] = asyncio.Queue()

    def refuse(self, *errors: ModelError) -> None:
        """The next opens fail with these errors, in order."""
        self._refusals.extend(errors)

    async def open(self, setup: VoiceSetup) -> FakeConnection:
        if self._refusals:
            raise self._refusals.pop(0)
        conn = FakeConnection(setup)
        self.connections.append(conn)
        self._opened.put_nowait(conn)
        return conn

    async def connection(self, within: float = 5) -> FakeConnection:
        return await asyncio.wait_for(self._opened.get(), within)
