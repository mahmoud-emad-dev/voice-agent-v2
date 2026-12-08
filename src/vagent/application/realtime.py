"""RealtimeVoicePort: the boundary to a native realtime voice model.

A native voice model is not a text model that also speaks: one connection stays open while
the visitor talks, audio streams both ways, the provider decides when a turn starts and
ends, the visitor can interrupt, and tool calls arrive on the same connection. So it has its
own port instead of TextModelPort.

The application sees only these types. Audio is 16-bit little-endian mono PCM at the rates
the connection states (`input_rate`, `output_rate`): a provider that wants something else
converts inside its adapter. Provider session ids and resumption handles are opaque
optimizations: the application session (in the SessionStore) stays the conversation, and a
lost provider connection is rebuilt from it.
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from vagent.application.ports import ToolCall, ToolDeclaration, ToolReply
from vagent.domain.sites import VoiceProfile
from vagent.domain.turns import Message


@dataclass(frozen=True)
class VoiceSetup:
    """What a new provider connection starts with: built by the application from the same
    sources a text turn uses (policy, site profile, memory, summary, recent turns, page)."""

    system: str
    history: Sequence[Message]
    tools: Sequence[ToolDeclaration]
    profile: VoiceProfile
    # An earlier connection's resumption handle (same application session); None: fresh.
    resume: str | None = None


# Events a connection yields, in the order the provider sends them.


@dataclass(frozen=True)
class AudioOut:
    pcm: bytes  # output_rate, 16-bit mono


@dataclass(frozen=True)
class InputText:
    """A piece of the provider's transcript of what the visitor said in this turn."""

    text: str


@dataclass(frozen=True)
class OutputText:
    """A piece of the transcript of the model's own speech."""

    text: str


@dataclass(frozen=True)
class ToolCalls:
    calls: tuple[ToolCall, ...]


@dataclass(frozen=True)
class ToolsCancelled:
    """The provider no longer wants these results (the visitor interrupted). Not an undo:
    an effect already committed by the application stays committed."""

    call_ids: tuple[str, ...]


@dataclass(frozen=True)
class Interrupted:
    """The visitor started speaking over the model: its audio still queued must be dropped."""


@dataclass(frozen=True)
class GenerationDone:
    """The model finished generating this turn (its audio may still be playing)."""


@dataclass(frozen=True)
class TurnDone:
    """The turn is over (after generation, or after an interruption)."""


@dataclass(frozen=True)
class VoiceUsage:
    """Tokens as the provider reports them, by modality where it says so."""

    input_tokens: int
    output_tokens: int
    input_audio_tokens: int = 0
    output_audio_tokens: int = 0
    cached_input_tokens: int = 0


@dataclass(frozen=True)
class Resumable:
    """A handle that can resume this provider session on a new connection."""

    handle: str


@dataclass(frozen=True)
class GoAway:
    """The provider will close this connection soon; reconnect (with a handle) before."""

    seconds_left: float | None


RealtimeEvent = (
    AudioOut
    | InputText
    | OutputText
    | ToolCalls
    | ToolsCancelled
    | Interrupted
    | GenerationDone
    | TurnDone
    | VoiceUsage
    | Resumable
    | GoAway
)


class RealtimeConnection(Protocol):
    """One open provider connection. `events` ends when the connection closes: normally
    (after `close`) or with ModelError."""

    input_rate: int
    output_rate: int

    async def send_audio(self, pcm: bytes) -> None: ...

    async def end_audio(self) -> None:
        """The microphone stopped (pause or mute): the provider may close the turn."""
        ...

    async def send_tool_replies(self, replies: Sequence[ToolReply]) -> None: ...

    async def send_note(self, text: str) -> None:
        """Text the model answers as if it were said to it now: how a result reaches a
        connection that never saw the call it answers."""
        ...

    async def add_context(self, text: str) -> None:
        """Text added to the conversation without asking for a reply (the page the visitor
        moved to). Send it between turns: a provider may cut a reply it arrives during."""
        ...

    def events(self) -> AsyncIterator[RealtimeEvent]: ...

    async def close(self) -> None: ...


class RealtimeVoicePort(Protocol):
    """A provider of native realtime voice sessions (protocol, endpoint and key)."""

    @property
    def protocol(self) -> str: ...

    async def open(self, setup: VoiceSetup) -> RealtimeConnection:
        """Connect and configure. Raises ModelError (the text port's error kinds)."""
        ...
