"""STTPort and TTSPort: the two speech boundaries of the cascade voice lane.

Cascade = speech-to-text -> the same TurnService as a typed turn -> text-to-speech. These
ports carry only what the cascade needs from a provider; provider SDK objects, wire formats
and keys stay in the adapters. Audio is 16-bit little-endian mono PCM at the rate each
stream states. Failures raise ModelError with the text port's error kinds.
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class SttConfig:
    # BCP-47 ("ar-EG", "en-US"), or "multi" for the provider's language detection.
    language: str
    # Words to boost (brands, product names): a bounded list from the site's catalog.
    keyterms: Sequence[str] = field(default_factory=tuple)


@dataclass(frozen=True)
class Partial:
    """Words recognised so far in the current utterance; may still change."""

    text: str


@dataclass(frozen=True)
class Final:
    """A finished utterance: the provider decided the visitor stopped speaking."""

    text: str
    # Where the utterance lies in the stream's audio (seconds from the stream's first
    # audio), when the provider says: it arrives only after the provider's end silence.
    start_s: float | None = None
    end_s: float | None = None
    confidence: float | None = None


SttEvent = Partial | Final


class SttStream(Protocol):
    rate: int

    async def send_audio(self, pcm: bytes) -> None: ...

    async def end(self) -> None:
        """No more audio for now (mic paused): finish the utterance in progress."""
        ...

    def events(self) -> AsyncIterator[SttEvent]: ...

    async def close(self) -> None: ...


class STTPort(Protocol):
    @property
    def model(self) -> str: ...

    async def open(self, config: SttConfig) -> SttStream: ...


@dataclass(frozen=True)
class TtsVoice:
    voice: str
    language: str  # BCP-47


class TTSPort(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def rate(self) -> int: ...

    def speak(self, text: str, voice: TtsVoice) -> AsyncIterator[bytes]:
        """The speech of `text` as PCM chunks, the first as soon as the provider has it.
        Cancelling the iteration cancels the request."""
        ...
