"""Groq speech as the cascade's bounded challenger: Whisper speech-to-text and Orpheus Arabic
text-to-speech, both plain HTTPS (API read 2026-11-18 from the provider's docs).

Speech-to-text. Whisper transcribes whole files, it does not stream. So this STT stream does
its own endpointing: an utterance starts when the microphone level stays above
`level_dbfs` for `min_speech_ms`, ends after `end_silence_ms` below it (or when the
microphone pauses), and is then sent as one WAV (`/audio/transcriptions`, `language` from
the profile, keyterms as Whisper's `prompt`, at most 224 tokens). Finals keep their order and
carry their place in the stream; there are no partial transcripts. Sounds too short to be
words are never sent: Whisper invents text for silence and noise.

Text-to-speech. `/audio/speech` takes at most 200 characters per request and answers WAV
only, so a reply is spoken sentence by sentence, each request starting when the previous
one was received.

The key goes only into the Authorization header; it is never logged. Evaluation only: free
tier, test clips; not configured for visitors' audio (its data terms are not for that).
"""

import asyncio
import io
import re
import wave
from collections.abc import AsyncIterator, Sequence

import httpx2
import numpy as np

from vagent.adapters.outbound.llm.openai_chat import error_kind_for_status
from vagent.application.interruption import FRAME_MS, level_dbfs
from vagent.application.ports import ModelError
from vagent.application.speech import Final, SttConfig, SttEvent, TtsVoice

BASE_URL = "https://api.groq.com/openai/v1"
RATE = 16000
TTS_RATE = 24000  # Orpheus answers 24 kHz mono 16-bit WAV (checked in the smoke)
MAX_TTS_CHARS = 200
MAX_PROMPT_CHARS = 600  # well inside Whisper's 224-token prompt for short terms
DEFAULT_VOICE = "fahad"


_LIMIT = re.compile(r"\(([A-Z]{2,5})\)")


class _Http:
    def __init__(self, api_key: str, base_url: str, timeout_s: float) -> None:
        self._client = httpx2.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
        )

    async def post(self, path: str, **kwargs: object) -> httpx2.Response:
        try:
            response = await self._client.post(path, **kwargs)  # type: ignore[arg-type]
        except httpx2.TimeoutException as error:
            raise ModelError("timeout", f"{path} timed out") from error
        except httpx2.HTTPError as error:
            raise ModelError("unavailable", type(error).__name__) from error
        if response.status_code != 200:
            retry = response.headers.get("retry-after")
            # Which limit refused it ("... requests per day (RPD) ..."): its short name only;
            # the provider's message also names the organization.
            limit = _LIMIT.search(response.text)
            raise ModelError(
                error_kind_for_status(response.status_code),
                f"{path} {response.status_code}" + (f" {limit.group(1)}" if limit else ""),
                status=response.status_code,
                retry_after_s=float(retry) if retry and retry.replace(".", "").isdigit() else None,
            )
        return response


class GroqWhisperStt:
    def __init__(
        self,
        *,
        api_key: str,
        model: str = "whisper-large-v3-turbo",
        level_dbfs: float = -40.0,
        min_speech_ms: int = 200,
        end_silence_ms: int = 500,
        base_url: str = BASE_URL,
        timeout_s: float = 10.0,
    ) -> None:
        self.model = model
        self._http = _Http(api_key, base_url, timeout_s)
        self._level = level_dbfs
        self._min_frames = min_speech_ms // FRAME_MS
        self._end_frames = end_silence_ms // FRAME_MS

    async def open(self, config: SttConfig) -> GroqWhisperStream:
        return GroqWhisperStream(self, config)

    async def transcribe(self, pcm: bytes, config: SttConfig) -> str:
        data: dict[str, str] = {"model": self.model, "response_format": "json", "temperature": "0"}
        if config.language != "multi":
            data["language"] = config.language.split("-")[0]
        if prompt := whisper_prompt(config.keyterms):
            data["prompt"] = prompt
        files = {"file": ("utterance.wav", wav(pcm, RATE), "audio/wav")}
        response = await self._http.post("/audio/transcriptions", data=data, files=files)
        return str(response.json().get("text") or "").strip()


class GroqWhisperStream:
    rate = RATE

    def __init__(self, stt: GroqWhisperStt, config: SttConfig) -> None:
        self._stt = stt
        self._config = config
        self._frame_bytes = 2 * RATE * FRAME_MS // 1000
        self._pending = b""
        self._sent_frames = 0  # frames seen so far: the stream's clock
        self._utterance: list[bytes] = []
        self._start_frame = 0
        self._speech = 0  # speech frames in the current utterance
        self._quiet = 0  # quiet frames since its last speech frame
        self._preroll: list[bytes] = []
        self._out: asyncio.Queue[asyncio.Task[Final | None] | None] = asyncio.Queue()

    async def send_audio(self, pcm: bytes) -> None:
        data = self._pending + pcm
        whole = len(data) - len(data) % self._frame_bytes
        self._pending = data[whole:]
        for i in range(0, whole, self._frame_bytes):
            self._frame(data[i : i + self._frame_bytes])

    async def end(self) -> None:
        self._finish()

    async def events(self) -> AsyncIterator[SttEvent]:
        while (task := await self._out.get()) is not None:
            final = await task  # in the order spoken; a failed request ends the stream
            if final is not None:
                yield final

    async def close(self) -> None:
        self._out.put_nowait(None)

    def _frame(self, frame: bytes) -> None:
        self._sent_frames += 1
        loud = level_dbfs(frame) >= self._stt._level
        if not self._utterance:
            self._preroll = [*self._preroll[-9:], frame]  # 200 ms before the speech began
            if loud:
                self._utterance = list(self._preroll)
                self._start_frame = self._sent_frames - len(self._preroll)
                self._speech, self._quiet = 1, 0
            return
        self._utterance.append(frame)
        if loud:
            self._speech += 1
            self._quiet = 0
        else:
            self._quiet += 1
            if self._quiet >= self._stt._end_frames:
                self._finish()

    def _finish(self) -> None:
        if not self._utterance:
            return
        audio, speech = b"".join(self._utterance), self._speech
        start_s = self._start_frame * FRAME_MS / 1000
        end_s = (self._sent_frames - self._quiet) * FRAME_MS / 1000
        self._utterance, self._preroll, self._speech, self._quiet = [], [], 0, 0
        if speech < self._stt._min_frames:
            return  # a click or a breath: nothing Whisper should read words into
        self._out.put_nowait(asyncio.ensure_future(self._read(audio, start_s, end_s)))

    async def _read(self, audio: bytes, start_s: float, end_s: float) -> Final | None:
        text = await self._stt.transcribe(audio, self._config)
        return Final(text, start_s=start_s, end_s=end_s) if text else None


class GroqOrpheusTts:
    rate = TTS_RATE

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "canopylabs/orpheus-arabic-saudi",
        base_url: str = BASE_URL,
        timeout_s: float = 15.0,
    ) -> None:
        self.model = model
        self._http = _Http(api_key, base_url, timeout_s)

    async def speak(self, text: str, voice: TtsVoice) -> AsyncIterator[bytes]:
        for part in tts_parts(text):
            body = {
                "model": self.model,
                "input": part,
                "voice": voice.voice or DEFAULT_VOICE,
                "response_format": "wav",
            }
            response = await self._http.post("/audio/speech", json=body)
            yield pcm_of(response.content, self.rate)


def whisper_prompt(keyterms: Sequence[str]) -> str:
    """Keyterms as Whisper's prompt: the spellings to prefer, cut to the prompt limit."""
    prompt = ""
    for term in keyterms:
        if len(prompt) + len(term) + 2 > MAX_PROMPT_CHARS:
            break
        prompt = f"{prompt}, {term}" if prompt else term
    return prompt


def tts_parts(text: str) -> list[str]:
    """The reply in pieces of at most MAX_TTS_CHARS, cut after sentences, then clauses,
    then words; never inside a word."""
    parts: list[str] = []
    for sentence in re.split(r"(?<=[.!?؟。\n])\s+", text.strip()):
        while len(sentence) > MAX_TTS_CHARS:
            cut = max(
                (sentence.rfind(mark, 0, MAX_TTS_CHARS) for mark in ("، ", ", ", "؛ ", "; ")),
                default=-1,
            )
            cut = cut + 1 if cut > 0 else sentence.rfind(" ", 0, MAX_TTS_CHARS)
            cut = cut if cut > 0 else MAX_TTS_CHARS
            parts.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            if parts and len(parts[-1]) + len(sentence) + 1 <= MAX_TTS_CHARS:
                parts[-1] = f"{parts[-1]} {sentence}"  # fewer requests: the limit is per request
            else:
                parts.append(sentence)
    return parts


def wav(pcm: bytes, rate: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buffer.getvalue()


def pcm_of(data: bytes, rate: int) -> bytes:
    """16-bit mono PCM at `rate` from a WAV answer (resampled if the provider changed it)."""
    try:
        with wave.open(io.BytesIO(data)) as source:
            channels, width, source_rate = (
                source.getnchannels(),
                source.getsampwidth(),
                source.getframerate(),
            )
            frames = source.readframes(source.getnframes())
    except (wave.Error, EOFError) as error:
        raise ModelError("malformed", "unreadable WAV from the speech engine") from error
    if width != 2:
        raise ModelError("malformed", f"WAV sample width {width}")
    samples = np.frombuffer(frames, dtype="<i2")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1).astype("<i2")
    if source_rate != rate and samples.size:
        positions = np.arange(0, samples.size, source_rate / rate)
        samples = np.interp(positions, np.arange(samples.size), samples).astype("<i2")
    return samples.tobytes()
