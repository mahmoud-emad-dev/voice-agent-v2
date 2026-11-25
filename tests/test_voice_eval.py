"""The voice clip runners' scoring and streaming helpers."""

import time
import wave
from pathlib import Path

import numpy as np
import pytest

from evals.voice.cascade import stream_live
from evals.voice.run import spoken_digits
from evals.voice.tts_bench import bench, summarize, write_run
from tests.fake_speech import FakeStt, FakeSttStream, FakeTts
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


@pytest.mark.anyio
async def test_the_tts_bench_times_each_line_and_keeps_its_audio(tmp_path: Path) -> None:
    lines = [
        {
            "id": "t-sa01",
            "lang": "ar",
            "dialect": "gulf",
            "locale": "ar-SA",
            "text": "تمام، هذا هو.",
        },
        {"id": "t-en01", "lang": "en", "locale": "en-US", "text": "Sure, here it is."},
    ]
    tts = FakeTts(chunks=3, gap_s=0.01)
    rows, audio = await bench(tts, lines, voice="v1", language=None, repeats=2)

    assert [(r["id"], r["repeat"], r["language"]) for r in rows] == [
        ("t-sa01", 0, "ar-SA"),
        ("t-sa01", 1, "ar-SA"),
        ("t-en01", 0, "en-US"),
        ("t-en01", 1, "en-US"),
    ]
    first = rows[0]
    assert first["error"] is None and first["audio_s"] == pytest.approx(0.3)
    assert first["first_audio_ms"] <= first["total_ms"]
    assert first["rtf"] == pytest.approx(first["total_ms"] / 1000 / 0.3, abs=0.002)
    summary = summarize(rows, tts="fake", model="fake-tts", voice="v1", price_per_m=10.0)
    write_run(tmp_path, rows, audio, tts.rate, summary)
    with wave.open(str(tmp_path / "t-sa01.wav")) as saved:  # first repeat, at the port's rate
        assert (saved.getframerate(), saved.getsampwidth(), saved.getnframes()) == (24000, 2, 7200)
    assert len((tmp_path / "rows.jsonl").read_text().splitlines()) == 4
    chars = 2 * (len(lines[0]["text"]) + len(lines[1]["text"]))
    assert summary["calls"] == 4 and summary["failures"] == 0
    assert summary["chars_sent"] == chars and summary["cost_usd"] == round(chars * 10 / 1e6, 4)
    assert summary["first_audio_ms_p50"] is not None and summary["by_lang"]["en"]["calls"] == 2


@pytest.mark.anyio
async def test_a_failed_tts_call_is_an_error_row_without_audio() -> None:
    line = {"id": "t-en02", "lang": "en", "locale": "en-US", "text": "Hello."}
    rows, audio = await bench(
        FakeTts(fail_after=0), [line], voice=None, language="ar-SA", repeats=1
    )

    assert rows[0]["error"] == "unavailable" and rows[0]["language"] == "ar-SA"
    assert rows[0]["first_audio_ms"] is None and rows[0]["rtf"] is None
    assert audio == {}
    summary = summarize(rows, tts="fake", model="fake-tts", voice="default", price_per_m=None)
    assert summary["failures"] == 1 and summary["errors"] == ["unavailable"]
    assert summary["first_audio_ms_p50"] is None and summary["cost_usd"] is None
