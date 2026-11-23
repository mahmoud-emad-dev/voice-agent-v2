"""The voice clip runners' scoring and streaming helpers."""

import time

import numpy as np
import pytest

from evals.voice.cascade import stream_live
from evals.voice.run import spoken_digits
from tests.fake_speech import FakeStt, FakeSttStream
from vagent.application.speech import Final, Partial, SttConfig, SttEvent


@pytest.mark.parametrize(
    ("spoken", "written"),
    [
        ("hold it for twenty seconds.", "hold it for 20 seconds."),
        ("under two thousand five hundred, please", "under 2500, please"),
        ("one hundred and fifty riyals", "150 riyals"),
        ("اضغط خمس ثواني", "اضغط 5 ثواني"),
        ("تحت المية وخمسين ريال", "تحت ال 100 و 50 ريال"),
        ("someone often stays alone", "someone often stays alone"),
    ],
)
def test_the_clip_score_reads_spoken_numbers_as_digits(spoken: str, written: str) -> None:
    # Only the eval's second score uses this: text checks expect "20 seconds", speech says it.
    assert spoken_digits(spoken) == written


class ScriptedStream(FakeSttStream):
    """Says each scripted event once the audio sent reaches its time (seconds)."""

    def __init__(self, script: list[tuple[float, SttEvent]]) -> None:
        super().__init__(SttConfig(language="en-US"))
        self.script = script

    async def send_audio(self, pcm: bytes) -> None:
        await super().send_audio(pcm)
        while self.script and self.sent_s >= self.script[0][0]:
            self._events.put_nowait(self.script.pop(0)[1])


class ScriptedStt(FakeStt):
    def __init__(self, script: list[tuple[float, SttEvent]]) -> None:
        super().__init__()
        self.script = script

    async def open(self, config: SttConfig) -> FakeSttStream:
        stream = ScriptedStream(self.script)
        self.streams.append(stream)
        return stream


@pytest.mark.anyio
async def test_a_streamed_clip_keeps_its_partials_and_counts_rewritten_words() -> None:
    script: list[tuple[float, SttEvent]] = [
        (0.10, Partial("show")),
        (0.16, Partial("show me")),
        (0.22, Partial("so me the")),  # rewrote "show": one revision
        (0.30, Partial("so me the Sony")),
        (0.44, Final("show me the Sony")),  # the final rewrote it back: another
    ]
    stt = ScriptedStt(script)
    clip = np.zeros(int(16000 * 0.3))  # 0.3 s of "speech"

    started = time.monotonic()
    row = await stream_live(stt, SttConfig(language="en-US"), clip)
    took = time.monotonic() - started

    assert row["heard"] == "show me the Sony"
    assert [p["text"] for p in row["partials"]][:2] == ["show", "show me"]
    assert row["revisions"] == 2
    assert row["first_partial_ms"] >= 80  # fed at real-time pace, not all at once
    assert 0.1 <= row["end_to_final_s"] <= 0.4
    assert 0.4 <= took < 1.0  # stopped at the final, not at the tail limit
    assert stt.streams[0].sent_s == pytest.approx(0.44, abs=0.03)
