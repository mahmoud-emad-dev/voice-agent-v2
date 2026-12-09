"""App-owned barge-in for native voice: the application, not the provider, decides whether
speech over the agent is a real interruption.

Why. With the provider's own turn detection every sound that starts like speech cuts the
agent off: in P8 short backchannels ("آه", "مم", "تمام", "uh-huh"), nearby talk and residual
echo interrupted 81-86 % of the time. The provider offers no setting that tells a
backchannel from a takeover, and once it has heard the sound the reply is already gone.

How. While the agent's audio is playing, the visitor's microphone audio is held back from
the provider and measured here instead. Speech that lasts `min_speech_ms` (short gaps
inside a word or between words count as speech) is a takeover: the browser drops its queued
audio at once and the held audio, from shortly before the speech began, goes to the provider,
whose own turn detection then interrupts the model and hears the whole utterance. Anything
shorter never reaches the provider, so it neither interrupts nor becomes a turn the model
answers afterwards. Outside playback, audio goes straight through as before.

The speech measure is deliberately plain (frame energy over a level): it is the one knob P9
tunes against the turn-taking clips, and a model-based detector replaces it only if it
measurably wins there.

Echo. On a phone's speaker the browser's echo canceller lets some of the agent's own voice
back into the microphone. Measured (audio-iso, 2026-12): at -20 dB that echo cut every reply
the provider judged; at -30 dB the bare model still cut itself. So the level is not fixed
while the agent plays: a frame counts as speech only when it is at most `agent_db` below the
agent's own audio playing around that moment (its loudest 20 ms within ECHO_WINDOW_S, as
the application sent it). Echo stays under that line; a visitor talking over the agent,
close to the microphone, is above it.
"""

import hashlib
import re
from collections import deque

import numpy as np

FRAME_MS = 20
# The agent's audio heard in a microphone frame is what was due to play up to this long
# before or after it: the room's audio source buffers up to 1 s ahead of what plays, then
# the network and the browser add their own (measured on staging: 1-1.5 s behind).
# 2.0 s before held the line up long after the agent's loud words, so a visitor's normal voice
# at the end of a reply stayed under it (17 rejected runs in 16 turns).
ECHO_WINDOW_S = (1.2, 0.3)  # (before, after)


# Speech over the agent long enough to take over waits this long at most for its words; then
# it takes over anyway (a long takeover is not transcribed before it ends).
WORDS_WAIT_S = 1.2
# An utterance that begins this close to the end of a reply that asked a question answers
# it: a turn, even when it is only "نعم" or "yes" (said over the agent's last words).
ANSWER_TAIL_S = 1.0


def asks(reply: str) -> bool:
    """Whether a reply ends with a question (its answer may be one backchannel word)."""
    return reply.rstrip().endswith(("?", "؟"))


def word_decision(text: str, final: bool, answers_question: bool) -> str | None:
    """What the words of speech over the agent decide, judged on the whole utterance (both
    voice lanes, D-086): any word that is not a backchannel takes over ("take_over"); a
    finished utterance of backchannels only lets the agent go on ("go_on"), unless it
    answers the agent's question; a partial backchannel decides nothing yet (None)."""
    if not text.strip():
        return None
    if not is_backchannel(text) or (final and answers_question):
        return "take_over"
    return "go_on" if final else None


class BargeInGate:
    """One playback's decision. Feed it the held microphone audio with `push`; it answers
    True once the speech is long enough to take over, and `held()` then returns the audio
    to forward. `reset()` before the next playback."""

    def __init__(
        self,
        *,
        rate: int,
        min_speech_ms: int,
        level_dbfs: float,
        gap_ms: int = 200,
        preroll_ms: int = 300,
        agent_db: float | None = None,
    ) -> None:
        self._frame_bytes = 2 * rate * FRAME_MS // 1000
        self._min_frames = max(1, min_speech_ms // FRAME_MS)
        self._gap_frames = gap_ms // FRAME_MS
        self._level = level_dbfs
        self._agent_db = agent_db
        self._agent: deque[tuple[float, float]] = deque()  # (plays at, dBFS) per 20 ms sent
        # Enough to replay the whole takeover from just before it began.
        self._held: deque[bytes] = deque(maxlen=(preroll_ms + min_speech_ms + gap_ms) // FRAME_MS)
        self._pending = b""
        self._speech = 0  # speech frames in the current run
        self._silence = 0  # silent frames since the run's last speech frame
        self.rejected = 0  # speech runs that ended before they counted as a takeover
        self._peak = -120.0  # the loudest frame of the run not yet decided
        self._line = 0.0  # the level it had to reach at that frame
        # The last rejected run, for the log: (speech ms, peak dBFS, line dBFS).
        self.last_rejected: tuple[int, float, float] | None = None

    def playing(self, pcm: bytes, rate: int, at: float) -> None:
        """The agent's audio as sent, due to start playing at `at` (monotonic seconds)."""
        if self._agent_db is None:
            return
        size = 2 * rate * FRAME_MS // 1000
        for i in range(0, len(pcm) - size + 1, size):
            self._agent.append((at + i / (2 * rate), level_dbfs(pcm[i : i + size])))

    def threshold(self, now: float) -> float:
        """The level speech must reach now: the fixed one, raised while the agent is loud."""
        before, after = ECHO_WINDOW_S
        while self._agent and self._agent[0][0] < now - before:
            self._agent.popleft()
        near = [db for at, db in self._agent if at <= now + after]
        if self._agent_db is None or not near:
            return self._level
        return max(self._level, max(near) + self._agent_db)

    def floor(self, pcm: bytes, now: float) -> bytes:
        """The microphone audio with every 20 ms under the echo line made silent: the
        agent's last words still coming back after it stopped, while the visitor's voice,
        louder, passes at once."""
        level = self.threshold(now)
        size = self._frame_bytes
        out = bytearray(pcm)
        for i in range(0, len(pcm) - size + 1, size):
            if level_dbfs(pcm[i : i + size]) < level:
                out[i : i + size] = bytes(size)
        return bytes(out)

    def push(self, pcm: bytes, now: float = 0.0) -> bool:
        level = self.threshold(now)
        data = self._pending + pcm
        whole = len(data) - len(data) % self._frame_bytes
        self._pending = data[whole:]
        taken = False
        for i in range(0, whole, self._frame_bytes):
            frame = data[i : i + self._frame_bytes]
            self._held.append(frame)
            if taken:
                continue  # the rest of this chunk is part of the takeover
            db = level_dbfs(frame)
            if db >= level:
                self._speech += 1
                self._silence = 0
                if db > self._peak:
                    self._peak, self._line = db, level
                if self._speech >= self._min_frames:
                    self._speech = self._silence = 0  # decided: not a rejected run
                    self._peak = -120.0
                    taken = True
            elif self._speech:
                self._silence += 1
                if self._silence > self._gap_frames:
                    self._reject()
        return taken

    @property
    def hearing(self) -> bool:
        """Speech has started and is not yet decided (a takeover, or rejected)."""
        return self._speech > 0

    @property
    def speech_ms(self) -> int:
        """Speech heard in the run not yet decided."""
        return self._speech * FRAME_MS

    def held(self) -> bytes:
        return b"".join(self._held) + self._pending

    def release(self) -> bytes:
        """The agent's audio ended while a run was still undecided: the held audio, for the
        provider (it is the visitor's words, said over the end of a reply), not a rejection."""
        held = self.held()
        self._held.clear()
        self._pending = b""
        self._speech = self._silence = 0
        self._peak = -120.0
        return held

    def reset(self) -> None:
        if self._speech:
            self._reject()
        self._held.clear()
        self._pending = b""
        self._speech = self._silence = 0

    def _reject(self) -> None:
        self.rejected += 1
        self.last_rejected = (self._speech * FRAME_MS, round(self._peak, 1), round(self._line, 1))
        self._speech = self._silence = 0
        self._peak = -120.0


def level_dbfs(frame: bytes) -> float:
    """RMS level of 16-bit PCM relative to full scale."""
    samples = np.frombuffer(frame, dtype="<i2").astype(np.float32)
    rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
    return 20 * float(np.log10(max(rms, 1.0) / 32768))


def heard_part(text: str, fraction: float) -> str:
    """The start of a reply that was audible before it was cut: the transcript cut at the
    same fraction as the audio, back to a word boundary."""
    if fraction >= 1:
        return text
    cut = int(len(text) * max(fraction, 0.0))
    if cut < len(text) and not text[cut].isspace():
        cut = max(text.rfind(" ", 0, cut), 0)  # a word half heard is not kept
    return text[:cut].rstrip()


# Words that acknowledge without taking the turn, in the visitor's languages (normalized as
# by `_words`). Written before any P9 measurement of it; a word joins only with evidence.
_ARABIC = "اه ااه ايوه ايوا ايو اي ايه ه هه مم م امم هم اها همم تمام طيب طب ماشي اوكي اوك صح صحيح زين نعم اكيد حلو كويس مظبوط بالظبط يب يس"  # noqa: E501, RUF001
_ENGLISH = "uh huh uhhuh uh-huh mhm mm hmm hm yeah yes yep yup ok okay right sure alright cool"
BACKCHANNELS = frozenset(_ARABIC.split() + _ENGLISH.split())
# Recorded with each cascade turn, so a result names the exact list it was measured with.
BACKCHANNELS_VERSION = hashlib.sha256("\n".join(sorted(BACKCHANNELS)).encode()).hexdigest()[:12]
# More words than this is a sentence, whatever they are.
MAX_BACKCHANNEL_WORDS = 3
_ARABIC_MARKS = re.compile(r"[\u064b-\u065f\u0670\u0640]")  # diacritics, dagger alef, tatweel
_REPEATS = re.compile(r"(.)\1{2,}")  # "ممممم", "ahhh": one sound held


def is_backchannel(text: str) -> bool:
    """Whether a transcript is only an acknowledgement ("آه", "تمام", "uh-huh"): heard over
    the agent, it lets the agent go on; any other word is a takeover."""
    words = _words(text)
    return 0 < len(words) <= MAX_BACKCHANNEL_WORDS and all(w in BACKCHANNELS for w in words)


def _words(text: str) -> list[str]:
    text = _ARABIC_MARKS.sub("", text.casefold())
    text = text.translate(str.maketrans("أإآٱىةؤئ", "اااايهوي"))
    text = re.sub(r"[^\w\s-]", " ", text)
    return [_REPEATS.sub(r"\1\1", w).strip("-") for w in text.split() if w.strip("-")]
