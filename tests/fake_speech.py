"""STT and TTS ports for tests, driven by the test.

FakeStt: the test finishes utterances (`stream.say("...")`) and reads the audio the
application sent. FakeTts: speaks any text as `chunks` chunks of quiet PCM, `gap_s` apart,
and remembers what it was asked to say.
"""

import asyncio
from collections.abc import AsyncIterator

from vagent.application.ports import ModelError
from vagent.application.speech import Final, Partial, SttConfig, SttEvent, TtsVoice


class FakeSttStream:
    rate = 16000

    def __init__(self, config: SttConfig) -> None:
        self.config = config
        self.audio: list[bytes] = []
        self.ends = 0
        self._events: asyncio.Queue[SttEvent | None] = asyncio.Queue()

    def say(self, text: str, start_s: float | None = None, end_s: float | None = None) -> None:
        self._events.put_nowait(Final(text, start_s=start_s, end_s=end_s))

    def hear(self, text: str) -> None:
        """Words so far in the utterance in progress (a partial transcript)."""
        self._events.put_nowait(Partial(text))

    @property
    def sent_s(self) -> float:
        return sum(map(len, self.audio)) / (2 * self.rate)

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.append(pcm)

    async def end(self) -> None:
        self.ends += 1

    async def events(self) -> AsyncIterator[SttEvent]:
        while (event := await self._events.get()) is not None:
            yield event

    async def close(self) -> None:
        self._events.put_nowait(None)


class FakeStt:
    model = "fake-stt"

    def __init__(self, refuse: ModelError | None = None) -> None:
        self.streams: list[FakeSttStream] = []
        self._refuse = refuse
        self._opened: asyncio.Queue[FakeSttStream] = asyncio.Queue()

    async def open(self, config: SttConfig) -> FakeSttStream:
        if self._refuse is not None:
            raise self._refuse
        stream = FakeSttStream(config)
        self.streams.append(stream)
        self._opened.put_nowait(stream)
        return stream

    async def stream(self, within: float = 5) -> FakeSttStream:
        return await asyncio.wait_for(self._opened.get(), within)


class FakeTts:
    model = "fake-tts"
    rate = 24000

    def __init__(
        self,
        chunks: int = 2,
        gap_s: float = 0.0,
        chunk_s: float = 0.1,
        fail_after: int | None = None,
    ) -> None:
        self.spoken: list[str] = []
        self._fail_after = fail_after
        self._chunks = chunks
        self._gap_s = gap_s
        self._chunk = b"\0\0" * int(self.rate * chunk_s)

    async def speak(self, text: str, voice: TtsVoice) -> AsyncIterator[bytes]:
        self.spoken.append(text)
        for i in range(self._chunks):
            if i == self._fail_after:
                raise ModelError("unavailable", "speech engine dropped")
            yield self._chunk
            await asyncio.sleep(self._gap_s)
