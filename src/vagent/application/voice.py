"""VoiceSession: the one owner of a native voice connection's lifecycle.

browser audio -> VoiceSession -> RealtimeVoicePort connection -> provider
provider events -> VoiceSession -> browser (audio, transcripts, state, page commands)

It owns the channel: the provider connection and its reconnects, turn boundaries, barge-in,
the session cap, the tool bridge and the order in which finished turns are stored. It owns
no business behaviour. The session, the context, the tools of each turn (ToolRunner with
the site's services and ports), the InteractionDispatcher and the fenced append all come
from TurnService, exactly as a typed turn gets them.

Turns. The provider decides when the visitor's turn ends and the model's begins. A turn
here is one exchange: the visitor's words (input transcript pieces) and the model's reply
(audio and its transcript), ending at the provider's turn-complete. Only the finished
transcripts are stored, as two session messages on channel "voice"; partial pieces go to the
browser for display and are never stored. No audio is stored.

Interruptions. When the provider says the visitor spoke over the model, the browser drops
its queued audio at once and the reply is stored as far as it was transcribed, marked
interrupted. A tool call the provider then cancels is only no longer wanted: an effect the
application already committed stays committed (tools never undo, and cart effects need the
visitor's click anyway). With `interruption = "app"` in the profile the application makes
that call instead (application/interruption.py): audio is held back while the agent is
audible, and a reply cut that way is stored as far as it was played.

Reconnects. Provider connections end: after ~10 minutes (GoAway first), on network errors,
on provider errors. The session resumes the provider session with its last handle when it
has one; otherwise, or if that fails, it opens a fresh provider session from the
application session as stored (the canonical conversation), so nothing the visitor said
and was stored is lost. At most `max_reconnects` in a row without a finished turn.

Delegated work. A connection whose surface delegates (application/execution.py) offers its
model one more tool, `delegate`, which does not block: the model goes on talking and
listening while a Delegations job runs. The provider's turn usually ends at the call, so the
job belongs to the connection, not to the turn. This session times the one truthful "one
moment" when the model said nothing itself, and gives the result back only while the visitor
still waits for it: a job they moved on from is closed silently, never spoken.
"""

import asyncio
import contextlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal

import structlog

from vagent.application.context import guide_note, language_button_note, page_update
from vagent.application.delegation import TOOL_NAME, Delegations, Job, Repeat, declaration
from vagent.application.grounding import unsupported_numbers
from vagent.application.interaction import InteractionDispatcher
from vagent.application.interruption import (
    ANSWER_TAIL_S,
    BACKCHANNELS_VERSION,
    FRAME_MS,
    WORDS_WAIT_S,
    BargeInGate,
    asks,
    heard_part,
    word_decision,
)
from vagent.application.ports import (
    ModelError,
    StateUnavailable,
    ToolCall,
    ToolReply,
    UnknownSession,
)
from vagent.application.prompts import in_other_language
from vagent.application.realtime import (
    AudioOut,
    GenerationDone,
    GoAway,
    InputText,
    Interrupted,
    OutputText,
    RealtimeConnection,
    RealtimeVoicePort,
    Resumable,
    ToolCalls,
    ToolsCancelled,
    TurnDone,
    VoiceSetup,
    VoiceUsage,
)
from vagent.application.speech import Final, SttConfig, STTPort, SttStream
from vagent.application.tools.runner import ToolExecution, TurnTools
from vagent.application.turn_service import (
    SessionBusy,
    TurnService,
    VoiceStart,
    command_ids,
    event_record,
    kept_words,
    recorded_args,
)
from vagent.domain.delegation import DelegatedResult, VoiceExecutionMode
from vagent.domain.page import PageState
from vagent.domain.sessions import SessionMessage
from vagent.domain.sites import VoiceProfile
from vagent.domain.turns import MAX_CONTENT_CHARS, TurnRequest, UIAck
from vagent.domain.ui_commands import UICommand
from vagent.observability.measurement import (
    ToolCallRecord,
    UICommandRecord,
    VoiceSessionRecord,
    VoiceTurnRecord,
)

logger = structlog.stdlib.get_logger("vagent.voice")

# Spoken-wait policy. While a blocking tool runs the model cannot speak, so the browser
# owns the wait: when a tool has been running this long without its result, it shows
# "checking" and plays a quiet cue (never words: words would be ours, not the shop's).
# Shorter waits stay silent, as a person would. The model may say a brief "one moment"
# before it calls a tool (voice prompt); facts only come after the result. The silence
# each visitor heard is recorded per turn (tool_silence_ms) to tune this number.
WAIT_CUE_MS = 2500

EndReason = Literal[
    "visitor",
    "session_cap",
    "provider_error",
    "state_error",
    "superseded",
    "shutdown",
    "audio_flood",
]

# Microphone audio may arrive faster than real time only in bursts (a network stall
# releasing queued frames). Past this budget the connection is closed: a client pushing
# audio faster than anyone can speak would spend provider time outside every turn limit.
REBUILD_LEASE_WAIT_S = 10.0
AUDIO_BURST_S = 4.0  # seconds of audio the bucket holds
AUDIO_PACE = 1.5  # refill, in seconds of audio per second
AUDIO_FLOOD_S = 30.0  # this far ahead of speech is no network burst: the connection closes
# App-owned barge-in: the agent counts as audible this long after its last audio is due to
# have played (the browser's output buffer and the room's echo).
PLAYBACK_TAIL_S = 0.3
# Playback can run this much behind what was sent (the room's buffers): until the browser
# says the agent's audio has drained, it counts as audible up to this long after its end.
PLAYBACK_LAG_S = 1.5
# The agent's echo reaches the server this long after the browser heard its audio end (the
# microphone's way back is slower than the message): until then audio under the echo
# line is silenced, and louder speech passes at once (a quick "yes" is not held back).
ECHO_RETURN_S = 0.8


# Delegated work. The visitor's transcript can trail the call it led to by a moment.
WORDS_GRACE_S = 0.4
# Before a request with no words yet is taken for a repeat of earlier work, its words get
# this much longer: a new question of the same kind would otherwise go unanswered.
REPEAT_WORDS_S = 1.0
# A result that arrives while the visitor is speaking waits for their words, which may end
# the wait for it: until this long after their last word, at most SPEAKING_MAX_S in all.
SPEAKING_TAIL_S = 1.2
SPEAKING_MAX_S = 6.0
# A result that finds the provider connection down waits this long for the next one.
RECONNECT_WAIT_S = 15.0
# A page the visitor moved to mid-call reaches the live model once it has settled this long
# (filters clicked in a row are told once), and only between turns: the provider cuts a
# reply that context arrives during. Checked every PAGE_POLL_S while a turn is under way.
PAGE_SETTLE_S = 0.6
PAGE_POLL_S = 0.2
# What makes a page change worth telling: where the visitor is, what the list holds and
# what the widget itself shows (its mode).
# The language (the widget's ع / EN switch) is told too: the replies follow it. Highlights,
# the recent trail and the read time do not change what "the second one" points at. Of an open
# quick view or comparison only which products it holds counts ("this one"): the agent's own
# steps inside it (a tab, a picture, a spec) are not news.
_PAGE_GIST = {
    "lang",
    "view",
    "route",
    "category",
    "query",
    "filters",
    "sort",
    "total",
    "visible",
    "product",
    "cart_count",
    "widget",
    "presentation_mode",
    "workspace_cards",
}
# Card outcomes that took effect: what is true of them now, and who can still change them.
_DONE = {
    "sent_to_the_shop": "it already went through and only the shop can change it",
    "being_sent_to_the_shop": "it is being sent to the shop and only the shop can change it",
    "added_to_the_cart": "it is in the cart and they can remove it there themselves",
}
# Page command outcomes that mean it did not happen on the visitor's screen.
_NOT_DONE = frozenset({"failed", "rejected"})
# Visual help beside the answer. Its failure is recorded (the ack) and never told to the model:
# a note here cut a useful answer short to talk about a frame around a card.
_VISUAL_HELP = frozenset({
    "highlight_products", "highlight_section", "focus_spec", "focus_criterion", "show_image",
    "switch_tab", "next_comparison_criterion", "previous_comparison_criterion",
    "filter_comparison", "close_quick_view", "close_comparison",
})  # fmt: skip
FILLERS = {"ar": "لحظة، أتأكد لك.", "en": "One moment, checking that."}


class AudioBudget:
    """The microphone's token bucket (AUDIO_BURST_S, AUDIO_PACE), shared by both lanes.

    A stalled network (wifi, a proxy) holds the microphone back and then releases it all at
    once: that audio is late, not hostile. Past the bucket it is dropped, not heard, and the
    conversation goes on; only a sender that stays AUDIO_FLOOD_S ahead of speech is closed."""

    def __init__(self) -> None:
        self._bytes = AUDIO_BURST_S * 32000
        self._at = time.monotonic()

    def spend(self, size: int, bytes_per_s: int) -> Literal["ok", "drop", "flood"]:
        """Take `size` bytes of audio: "ok" to use it, "drop" when it came too fast, "flood"
        once the sender is far past anything a person can say."""
        now = time.monotonic()
        refill = (now - self._at) * AUDIO_PACE * bytes_per_s
        self._bytes = min(AUDIO_BURST_S * bytes_per_s, self._bytes + refill) - size
        self._at = now
        if self._bytes >= 0:
            return "ok"
        return "flood" if self._bytes < -AUDIO_FLOOD_S * bytes_per_s else "drop"


# Words typed while voice is on (both lanes): one visitor turn each, at most this long and
# this many a minute, the pace of typed turns.
MAX_TYPED_CHARS = 2000
TYPED_PER_MINUTE = 10


class TypedBudget:
    """At most TYPED_PER_MINUTE typed turns in any minute of one voice connection."""

    def __init__(self) -> None:
        self._at: list[float] = []

    def allow(self) -> bool:
        now = time.monotonic()
        self._at = [t for t in self._at if now - t < 60.0]
        if len(self._at) >= TYPED_PER_MINUTE:
            return False
        self._at.append(now)
        return True


@dataclass(frozen=True)
class VoicePricing:
    """List prices per million tokens, by modality (the provider reports both)."""

    text_in: float = 0.0
    audio_in: float = 0.0
    text_out: float = 0.0
    audio_out: float = 0.0

    def cost_usd(self, usage: VoiceUsage) -> float:
        text_in = max(0, usage.input_tokens - usage.input_audio_tokens)
        text_out = max(0, usage.output_tokens - usage.output_audio_tokens)
        total = (
            text_in * self.text_in
            + usage.input_audio_tokens * self.audio_in
            + text_out * self.text_out
            + usage.output_audio_tokens * self.audio_out
        )
        return round(total / 1_000_000, 6)


class VoiceClient:
    """What the coordinator sends to the browser. The channel adapter implements it."""

    async def audio(self, pcm: bytes) -> None:
        raise NotImplementedError

    async def message(self, kind: str, **fields: Any) -> None:
        raise NotImplementedError


@dataclass
class _Turn:
    turn_id: str
    started: float
    heard: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    # The model wrote tags into its words (see without_markup): they are neither shown nor
    # stored. `held` is an unfinished tag kept until the next piece completes it.
    markup: bool = False
    markup_tag: str = ""  # inside this tag: words dropped up to its closing tag
    wrote_call: bool = False  # one of the tags was a tool call written as text
    held: str = ""
    in_note: bool = False  # inside the model's own English note (see without_notes)
    name_open: str = ""  # a product name its next words may complete (see WrittenNames)
    first_audio: float | None = None
    tool_called: float | None = None  # the turn's first tool call
    audio_after_tool: float | None = None
    last_heard: float | None = None
    first_heard: float | None = None
    audio_out_bytes: int = 0
    interrupted: bool = False
    # App-owned barge-in only: bytes of the reply's audio played before the visitor took over.
    heard_bytes: int | None = None
    generation_done: float | None = None
    tools: TurnTools | None = None
    dispatcher: InteractionDispatcher | None = None
    commands: list[UICommand] = field(default_factory=list)
    cancelled: set[str] = field(default_factory=set)
    tool_tasks: list[asyncio.Task[None]] = field(default_factory=list)
    usage: list[VoiceUsage] = field(default_factory=list)
    delegations: list[str] = field(default_factory=list)  # ids of the work this turn asked for

    @property
    def user_text(self) -> str:
        return "".join(self.heard).strip()[:MAX_CONTENT_CHARS]

    @property
    def reply_text(self) -> str:
        return "".join(self.said).strip()[:MAX_CONTENT_CHARS]


# A tag the model wrote into its words: <name …>, </name> or <name …/>.
_TAG = re.compile(r"<\s*(/?)\s*([A-Za-z_][\w:.-]*)[^<>]{0,300}?(/?)\s*>")
_TAG_START = re.compile(r"<\s*/?\s*[A-Za-z_]")
MARKUP_NOTE = (
    "[From the website, not the visitor] Your last reply wrote a tool call or tags as text. "
    "That does nothing and the visitor did not see it. Never write tool calls or tags: call "
    "the tool. Call the tool their request needs now, then answer them."
)


_ARABIC = re.compile(r"[\u0600-\u06ff]")
_LATIN_WORD = re.compile(r"[A-Za-z]+")


def without_notes(turn: _Turn, text: str, lang: str) -> str:
    """An Arabic reply's transcript without the model's own English note. Gemini Live once put
    its planning into the transcript between spoken Arabic words ("…\nMissing: details,
    payment.\nI need to relay this summary… I must speak in Saudi Arabic"); the audio was
    Arabic only. Speech has no line breaks: in a piece with one, a line with English words
    and no Arabic is written text and is dropped, as are the lowercase words that continue
    it in the next pieces; the first Arabic words end the note. Product names in a spoken
    sentence (no line break) are kept."""
    if lang != "ar":
        return text
    if turn.in_note and not _ARABIC.search(text) and re.match(r"\s*[a-z]", text):
        return ""  # the note goes on: "to relay this summary and ask the user"
    turn.in_note = False
    if "\n" not in text:
        return text
    kept: list[str] = []
    for line in text.split("\n"):
        if not _ARABIC.search(line) and len(_LATIN_WORD.findall(line)) >= 2:
            turn.in_note = True
            continue
        if _ARABIC.search(line):
            turn.in_note = False
        kept.append(line)
    return " ".join(part for part in kept if part.strip())


def without_markup(turn: _Turn, text: str) -> str:
    """The part of a reply transcript piece the visitor may see. Gemini Live sometimes writes
    tags into its words: its tool call ("<tool_call>search_products{…}</tool_call>")
    or, after a rebuilt connection, the page context it was given. Shown,
    they leaked into the caption; stored, later turns waited for results that never came. A
    tag and everything up to its closing tag is dropped; the words after it are kept. Pieces
    stream, so a tag split across them is held until it is complete."""
    buf, turn.held = turn.held + text, ""
    out: list[str] = []
    while buf:
        if turn.markup_tag:  # inside <name>…: drop up to </name>
            end = re.search(rf"<\s*/\s*{re.escape(turn.markup_tag)}\s*>", buf)
            if end is None:
                turn.held = buf[-(len(turn.markup_tag) + 8) :]
                break
            buf, turn.markup_tag = buf[end.end() :], ""
            continue
        at = buf.find("<")
        if at < 0:
            out.append(buf)
            break
        out.append(buf[:at])
        buf = buf[at:]
        if not _TAG_START.match(buf) and len(buf) > 3:
            out.append("<")  # a plain "<" in the words
            buf = buf[1:]
            continue
        tag = _TAG.match(buf)
        if tag is None:
            if len(buf) > 400:  # never completed: not a tag after all
                out.append(buf)
                break
            turn.held = buf  # wait for the rest of it
            break
        turn.markup = True
        turn.wrote_call = turn.wrote_call or "tool" in tag.group(2).lower()
        buf = buf[tag.end() :]
        if not tag.group(1) and not tag.group(3):
            turn.markup_tag = tag.group(2)
    return "".join(out)


def _card_news(outcome: dict[str, Any]) -> str:
    news = (
        "they answered the card, so it is closed. Say the outcome given here in one short sentence."
    )
    if state := _DONE.get(outcome["status"]):
        news += (
            " From now on do not say that nothing was sent or that they still have to confirm. "
            f"If they ask to cancel or stop it, say only that {state}."
        )
    return news


def _already_asked(reply: ToolReply) -> ToolReply:
    """A cart offer made after its own question was spoken: told to ask, the model asked the
    same thing again in the same breath."""
    if reply.content.get("status") != "awaiting_visitor_confirmation":
        return reply
    note = (
        "The offer is on their screen and nothing was added. They have just heard you ask: do "
        "not ask or say it again. Say nothing more now; their next turn answers."
    )
    content = {k: v for k, v in reply.content.items() if k != "ask"}
    return replace(reply, content={**content, "note": note})


class VoiceSession:
    def __init__(
        self,
        *,
        port: RealtimeVoicePort,
        service: TurnService,
        request: TurnRequest,
        profile: VoiceProfile,
        client: VoiceClient,
        record: Callable[[Any], None],
        pricing: VoicePricing,
        max_reconnects: int = 2,
        words: STTPort | None = None,
        words_config: SttConfig | None = None,
        words_wait_s: float = WORDS_WAIT_S,
        mode: VoiceExecutionMode | None = None,
        demo: bool = False,
    ) -> None:
        """`mode`: this connection's own execution mode (None: the deployment's). `demo`: tell
        the browser which path served each delegated request."""
        self._port = port
        self._service = service
        self._request = request
        self._profile = profile
        self._client = client
        self._record = record
        self._pricing = pricing
        self._max_reconnects = max_reconnects
        self._mode = mode
        self._demo = demo
        self._delegations: Delegations | None = None
        self._jobs: set[asyncio.Task[None]] = set()  # delegated calls and card news under way
        self._delegated_calls: dict[str, Job] = {}  # by the provider's call id
        # The provider connection each delegated answer was given to, by request id.
        self._answered_on: dict[str, RealtimeConnection | None] = {}
        self._connected = asyncio.Event()
        # Everything delegated work gave the model to speak from, to check what it says.
        self._given: list[Any] = []
        self._told: dict[str, dict[str, Any]] = {}  # answered cards, by id: their outcome
        self._refused: set[tuple[str, int]] = set()  # page commands told as not done
        self._said: list[str] = []  # the visitor's finished turns, for the same check
        self.connection_id = uuid.uuid4().hex[:16]
        self.shop_cart = request.shop_cart
        self._start: VoiceStart | None = None
        self._conn: RealtimeConnection | None = None
        self._handle: str | None = None
        self._on_fallback = False  # the profile's fallback model serves from now on
        self._turn: _Turn | None = None
        self._next_heard: list[str] = []
        self._typed = TypedBudget()
        self._typed_echo: list[str] = []  # typed words shown after the cut turn's turn_done
        self._stopped = asyncio.Event()
        self._end: EndReason = "visitor"
        self._store: asyncio.Queue[_Turn | None] = asyncio.Queue()
        self._audio_budget = AudioBudget()
        self._opened = time.monotonic()
        self._go_away_pending = False  # the provider will close soon: reconnect between turns
        self._turn_finished_since_open = False
        self._gate: BargeInGate | None = None
        if profile.interruption == "app":
            self._gate = BargeInGate(
                rate=16000,
                min_speech_ms=profile.barge_in_ms,
                level_dbfs=profile.barge_in_dbfs,
                agent_db=profile.barge_in_agent_db,
            )
        # Word evidence (profile.barge_in_words, app interruption): a side speech-to-text
        # hears only the speech held over the agent, and its words decide (D-086).
        self._words = words if profile.interruption == "app" and profile.barge_in_words else None
        self._words_config = words_config or SttConfig(language=profile.language_code or "multi")
        # How long held speech waits for its words: a streaming STT gives them while the
        # visitor speaks, a batch one only after the speech ends.
        self._words_wait_s = words_wait_s
        self._held_words: list[bytes] | None = None  # held speech its words now decide
        self._words_since = 0.0
        self._words_stream: SttStream | None = None
        self._playing: _Turn | None = None  # the turn whose audio the browser plays last
        self._playing_until = 0.0  # when the agent's audio sent so far ends playing
        self._sent_at = 0.0  # when the agent's last audio was sent
        self._drained_at = 0.0  # when the browser last said the agent's audio had drained
        self._paused_at: float | None = None  # the agent's audio is paused (pause_on_speech)
        self._paused_s = 0.0  # how long the playing turn's audio was paused before
        self._queued: asyncio.Task[None] | None = None  # the last finished turn not yet queued
        self._silenced = asyncio.Event()  # the agent's audio was stopped or ended early
        # The page the live model knows (its gist) and a newer one waiting to be told.
        self._page_known = _gist(request.page, checkout=service.shopping_state)
        self._page_news: str | None = None
        self._page_moved_at = 0.0
        # The language the visitor chose (a switch during the call reaches the model with
        # the page) and the one the live model was last told.
        self._lang: Literal["ar", "en"] = request.page.lang if request.page else "ar"
        self._lang_told = self._lang
        self._button_told = False  # where to change the language: said once a call
        self._page_teller: asyncio.Task[None] | None = None
        self._guides_told: set[str] = set()  # store guides this connection already has
        self.stats: dict[str, Any] = {
            "turns": 0,
            "stored": 0,
            "interruptions": 0,
            "barge_ins_rejected": 0,
            "barge_ins_forwarded": 0,
            "backchannels": 0,
            "side_stt_s": 0.0,
            "cancelled_calls": 0,
            "delegations": 0,
            "fillers": 0,
            "stale_results": 0,
            "repeated_requests": 0,
            "markup_replies": 0,
            "provider_connections": 0,
            "resumed": 0,
            "rebuilt": 0,
            "go_away": 0,
            "fallback": 0,
            "page_events": 0,
            "page_stale": 0,
            "page_notes": 0,
            "guides": [],  # [turn, guide, what chose it, "tool result" or "next turn"]
            "audio_in_bytes": 0,
            "audio_dropped_bytes": 0,
            "audio_out_bytes": 0,
            "errors": [],
            "input_tokens": 0,
            "output_tokens": 0,
            "input_audio_tokens": 0,
            "output_audio_tokens": 0,
            "cost_usd": 0.0,
        }

    @property
    def session_id(self) -> str | None:
        return self._start.session.session_id if self._start else None

    async def begin(self) -> VoiceStart:
        """Resolve the session and its context (TurnService). Raises like voice_start."""
        start = self._start = await self._service.voice_start(self._request, mode=self._mode)
        self._lang = self._lang_told = start.lang
        if start.surface.delegated:
            self._delegations = Delegations(self._service, start, self.connection_id, self._record)
        return start

    async def run(self) -> EndReason:
        """Serve the connection until the visitor stops, the cap, or a provider failure."""
        start = self._start or await self.begin()
        session_id = start.session.session_id
        active = self._service.voice_active
        active[session_id] = self.connection_id
        storer = asyncio.create_task(self._store_turns())
        try:
            async with asyncio.timeout(self._profile.max_session_s):
                await self._serve()
        except TimeoutError:
            self._end = "session_cap"
        except Exception:
            # Never leave the browser without "closed"; the cause is in the log.
            logger.exception("voice connection failed")
            self._end = "state_error"
        finally:
            if active.get(session_id) == self.connection_id:
                del active[session_id]
            if self._words_stream is not None:
                await _close_words(self._words_stream)
                self._words_stream = None
            await self._close_connection()
            if self._delegations is not None:
                await self._delegations.aclose("connection_ended")
            for job in self._jobs:
                job.cancel()
            await asyncio.gather(*self._jobs, return_exceptions=True)
            await self._finish_turn(final=True)
            self._playing_until = 0.0  # nothing plays any more: queue held turns now
            self._paused_at = None
            self._silenced.set()
            await self._queued_turns()
            self._store.put_nowait(None)
            await storer
            self._record_session()
        await self._client.message("closed", reason=self._end)
        return self._end

    def stop(self, reason: EndReason = "visitor") -> None:
        """End the connection; the first reason given is the one recorded."""
        if not self._stopped.is_set():
            self._end = reason
        self._stopped.set()

    async def audio(self, pcm: bytes) -> None:
        """Visitor audio from the browser, at the connection's input rate. Dropped while
        no provider connection is open (the browser shows "reconnecting")."""
        self.stats["audio_in_bytes"] += len(pcm)
        rate = 2 * (self._conn.input_rate if self._conn else 16000)  # bytes per second
        budget = self._audio_budget.spend(len(pcm), rate)
        if budget != "ok":
            self.stats["audio_dropped_bytes"] += len(pcm)
            if budget == "flood" and not self._stopped.is_set():
                logger.warning("voice audio flood: closing", connection=self.connection_id)
                self.stop("audio_flood")
            return
        if self._conn is None:
            return
        if self._held_words is not None:  # long enough to take over: its words decide
            self._held_words.append(pcm)
            await self._feed_words(pcm)
            if time.monotonic() - self._words_since > self._words_wait_s:
                pcm = self._words_decide("take_over")  # no words yet: never uninterruptible
            else:
                pcm = bytes(len(pcm))
        elif self._gate is not None and self._gate.hearing and not self._agent_audible():
            # The agent's audio ended with speech over its end still undecided: those are the
            # visitor's words, and the provider gets them (dropping them made people repeat).
            pcm = self._gate.release() + pcm
            self.stats["barge_ins_forwarded"] += 1
            logger.info("voice.barge_in.forwarded_at_end", bytes=len(pcm))
        elif self._gate is not None and self._agent_audible():
            # Held back: only a takeover reaches the provider (application/interruption.py).
            # The provider still gets the same length of silence: its stream must never stop
            # (a gap in the microphone stream left the next turn unanswered in P8).
            accepted = self._gate.push(pcm, time.monotonic())
            if self._gate.rejected > self.stats["barge_ins_rejected"]:
                ms, peak, line = self._gate.last_rejected or (0, 0.0, 0.0)
                logger.info(
                    "voice.barge_in.rejected",
                    speech_ms=ms,
                    peak_dbfs=peak,
                    line_dbfs=line,
                    audible_s=round(self._audible_s(), 2),
                )
            self.stats["barge_ins_rejected"] = self._gate.rejected
            if self._profile.pause_on_speech and not accepted:
                if self._paused_at is None:
                    if self._gate.speech_ms >= max(self._profile.pause_after_ms, FRAME_MS):
                        self._pause()
                elif not self._gate.hearing:
                    self._resume()
            # On a takeover the held speech follows the silence that stood in for it: the
            # provider's timeline runs a little behind the visitor's, nothing is heard twice.
            if accepted and self._words is not None:
                pcm = await self._await_words(len(pcm))
            else:
                pcm = self._take_over() if accepted else bytes(len(pcm))
        elif self._gate is not None and time.monotonic() < self._drained_at + ECHO_RETURN_S:
            pcm = self._gate.floor(pcm, time.monotonic())
        with contextlib.suppress(ModelError):
            await self._conn.send_audio(pcm)

    def _agent_audible(self) -> bool:
        return self._audible_s() > 0

    def _audible_s(self) -> float:
        """How much longer the agent is heard. Playback outlives the provider's turn: a
        reply is generated faster than it plays."""
        turn = self._playing
        if turn is None or turn.interrupted:
            return 0.0
        if self._paused_at is not None:  # the rest waits in the browser until decided
            return PLAYBACK_TAIL_S
        left = self._playing_until + PLAYBACK_TAIL_S - time.monotonic()
        if left <= 0 and self._drained_at < self._sent_at:  # may still be playing
            left += PLAYBACK_LAG_S
        return left

    async def card_decided(self, kind: Literal["return", "cart"], card_id: str) -> None:
        """The browser says the visitor answered a card: tell the model what really happened.
        The click went through its own endpoint; the outcome is read from the stored state,
        so a browser can only make the model hear the truth about its own visitor's card."""
        if self._start is None:
            return
        outcome = await self._service.card_outcome(self._start, kind, card_id)
        if outcome is None or card_id in self._told:
            return
        self._told[card_id] = outcome
        self._track(self._tell(outcome))

    async def ui_failed(self, acks: Sequence[UIAck]) -> None:
        """The page reports commands it did not carry out (failed: the shop's own dialog was
        open; rejected: invalid). Quick view and other page changes run after the reply is
        heard, so the model is told at once, once per command. A stale or repeated command is
        no failure: a newer one took its place, and a note made the agent apologise for a
        page that was open; visual help is not worth a word either."""
        failed = [
            a
            for a in acks
            if a.status in _NOT_DONE
            and a.type not in _VISUAL_HELP
            and a.detail != "duplicate"
            and (a.type, a.seq) not in self._refused
        ]
        if not failed or self._conn is None:
            return
        self._refused.update((a.type, a.seq) for a in failed)
        what = "; ".join(f"{a.type} ({a.detail or 'refused by the page'})" for a in failed[:5])
        with contextlib.suppress(ModelError):
            await self._conn.send_note(
                "[From the website, not the visitor: these page actions did not happen: "
                f"{what}. Only if they asked for it and the page context does not show it: "
                "say so briefly, with another way to get there (the shop's own window, like the "
                "bag, may be in the way). Otherwise say nothing about this and never apologise "
                "for it: carry on.]"
            )

    async def _tell(self, outcome: dict[str, Any]) -> None:
        # At once, even over the agent's own words: what it says about the card is out of date
        # now, and a visitor who speaks next must be answered from the outcome.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._connected.wait(), RECONNECT_WAIT_S)
        if self._conn is None:
            return
        self._given.append(outcome)
        note = json.dumps(outcome, ensure_ascii=False)
        with contextlib.suppress(ModelError):
            await self._conn.send_note(
                f"[From the website, not the visitor: {_card_news(outcome)}] {note}"
            )

    async def page_changed(self, page: PageState) -> None:
        """The visitor's page moved during the conversation: the next turn's page commands
        are planned against it (the stored session page, as for a typed turn), and the live
        model is told once the page settles, between turns. Its system prompt keeps the
        page the call started on, so without this "the second one" would point into an old
        list until a reconnect."""
        if self._start is None:
            return
        self.stats["page_events"] += 1
        shown = await self._service.voice_page(self._start, page)
        if shown is None:
            self.stats["page_stale"] += 1
        else:
            self._lang = page.lang
        gist = _gist(page, checkout=self._service.shopping_state)
        if shown is None or gist == self._page_known:
            return
        self._page_known, self._page_news = gist, shown
        self._page_moved_at = time.monotonic()
        if self._page_teller is None or self._page_teller.done():
            self._page_teller = asyncio.create_task(self._tell_page())
            self._jobs.add(self._page_teller)
            self._page_teller.add_done_callback(self._jobs.discard)

    async def _tell_page(self) -> None:
        while self._page_news is not None:
            settled = self._page_moved_at + PAGE_SETTLE_S - time.monotonic()
            if settled > 0:
                await asyncio.sleep(settled)
                continue
            if self._conn is None or self._turn is not None:  # down, or a turn under way
                await asyncio.sleep(PAGE_POLL_S)
                continue
            news, self._page_news = self._page_news, None
            switched = self._lang if self._lang != self._lang_told else None
            self._lang_told = self._lang
            with contextlib.suppress(ModelError):
                await self._conn.add_context(page_update(news, switched))
                self.stats["page_notes"] += 1

    def played_out(self) -> None:
        """The browser heard the agent's audio drain (the last of what was sent played)."""
        self._drained_at = time.monotonic()

    def _pause(self) -> None:
        """Speech started over the agent: silence it in the browser until it is decided."""
        self._paused_at = time.monotonic()
        self._spawn(self._client.message("hold"))

    def _resume(self) -> None:
        """The speech was not a takeover: the agent goes on from where it was paused."""
        if self._paused_at is not None:
            paused = time.monotonic() - self._paused_at
            self._playing_until += paused  # it did not play meanwhile
            self._paused_s += paused
            self._paused_at = None
        self._spawn(self._client.message("release"))

    async def _await_words(self, size: int) -> bytes:
        """Speech over the agent is long enough to take over: keep holding it, silent, and
        let a side speech-to-text hear it. Returns what the provider gets now: silence, or
        the held speech when the side STT cannot be opened (the length rule decides then)."""
        assert self._gate is not None and self._words is not None
        held = self._gate.held()
        self._gate.reset()
        self._held_words = [held]
        self._words_since = time.monotonic()
        if self._paused_at is None:
            self._pause()
        try:
            self._words_stream = await self._words.open(self._words_config)
        except ModelError as error:
            logger.warning("side speech-to-text unavailable", error_kind=error.kind)
            return self._words_decide("take_over")
        stream = self._words_stream
        self._spawn(self._read_words(stream))
        await self._feed_words(held)
        return bytes(size)

    async def _feed_words(self, pcm: bytes) -> None:
        if self._words_stream is not None:
            self.stats["side_stt_s"] += len(pcm) / (2 * 16000)
            with contextlib.suppress(ModelError):
                await self._words_stream.send_audio(pcm)

    async def _read_words(self, stream: SttStream) -> None:
        async for event in stream.events():
            if self._words_stream is not stream or self._held_words is None:
                return  # decided already (or the next hold has its own stream)
            decision = word_decision(event.text, isinstance(event, Final), self._answers())
            if decision is not None:
                pcm = self._words_decide(decision)
                if pcm and self._conn is not None:
                    with contextlib.suppress(ModelError):
                        await self._conn.send_audio(pcm)

    def _answers(self) -> bool:
        """The held speech began in the last ANSWER_TAIL_S of a reply ending in a question:
        its answer, a turn even if it is only "نعم" (W1)."""
        turn = self._playing
        if turn is None or turn.generation_done is None or not asks(turn.reply_text):
            return False
        began = self._words_since - self._profile.barge_in_ms / 1000
        return self._playing_until - began <= ANSWER_TAIL_S

    def _words_decide(self, decision: str) -> bytes:
        """End the hold: on a takeover return all the held speech for the provider; on a
        backchannel the agent goes on and the speech is dropped."""
        held = b"".join(self._held_words or [])
        self._held_words = None
        stream, self._words_stream = self._words_stream, None
        if stream is not None:
            self._spawn(_close_words(stream))
        if decision == "take_over":
            return self._take_over(held) if self._playing is not None else held
        self.stats["backchannels"] += 1
        self._resume()
        return b""

    def _take_over(self, held: bytes | None = None) -> bytes:
        """The visitor took over: stop the agent's audio in the browser now and return the
        held speech for the provider, whose turn detection then interrupts the model."""
        gate, turn, conn = self._gate, self._playing, self._conn
        assert gate is not None and turn is not None and conn is not None
        now = time.monotonic()
        paused = self._paused_s + (now - self._paused_at if self._paused_at is not None else 0.0)
        self._paused_at = None
        played = int((now - (turn.first_audio or now) - paused) * 2 * conn.output_rate)
        turn.heard_bytes = min(played, turn.audio_out_bytes)
        turn.interrupted = True
        self._playing_until = 0.0
        self._silenced.set()
        self.stats["interruptions"] += 1
        self._spawn(self._client.message("interrupted", turn_id=turn.turn_id))
        if held is None:
            held = gate.held()
        gate.reset()
        return held

    async def typed(self, text: str) -> None:
        """Words the visitor typed while voice is on: one more visitor turn in this
        conversation, answered aloud like spoken words. A reply in progress is cut as if they
        had spoken over it (stored as far as it was heard), and the words wait for its end,
        as interrupting speech does; between turns they start the next turn at once."""
        text = text.strip()[:MAX_TYPED_CHARS]
        conn = self._conn
        if not text or conn is None:
            return
        if not self._typed.allow():
            await self._client.message("error", code="rate_limited", retryable=True)
            return
        turn = self._turn
        if turn is not None and (turn.first_audio is not None or turn.said or turn.tool_called):
            # The agent is answering: cut it like a barge-in. The provider interrupts that
            # reply on the new input and ends its turn; the typed words then open the next.
            if not turn.interrupted:
                if self._gate is not None and self._playing is turn:
                    self._take_over()
                else:
                    turn.interrupted = True
                    self.stats["interruptions"] += 1
                    await self._client.message("interrupted", turn_id=turn.turn_id)
            self._next_heard.append(text)
            self._typed_echo.append(text)
        else:
            if turn is None and self._playing is not None and self._agent_audible():
                # A finished reply still playing in the browser: stop it there.
                if self._gate is not None:
                    self._take_over()
                else:
                    self._playing_until = 0.0
                    await self._client.message("interrupted", turn_id=self._playing.turn_id)
            current = self._current()  # a turn of their own, or words added to the one begun
            current.heard.append(text)
            current.last_heard = time.monotonic()
            current.first_heard = current.first_heard or current.last_heard
            await self._client.message("heard", text=text)
        with contextlib.suppress(ModelError):
            await conn.send_note(text)

    async def mic_paused(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(ModelError):
                await self._conn.end_audio()

    # --- provider connection ------------------------------------------------------------

    async def _serve(self) -> None:
        failures = 0
        open_failures = 0  # opens in a row that failed, for the fallback rule
        while not self._stopped.is_set():
            try:
                self._conn = await self._open()
            except ModelError as error:
                failures += 1
                open_failures += 1
                self._note_error(error)
                if self._fall_back(error, open_failures):
                    failures = open_failures = 0
                    continue
                if failures > self._max_reconnects or error.kind == "rejected":
                    self._end = "provider_error"
                    return
                await self._client.message("state", state="reconnecting")
                await asyncio.sleep(min(2.0, 0.5 * failures))
                continue
            open_failures = 0
            await self._client.message(
                "ready",
                session_id=self.session_id,
                connection_id=self.connection_id,
                input_rate=self._conn.input_rate,
                output_rate=self._conn.output_rate,
                max_session_s=self._profile.max_session_s,
                wait_cue_ms=WAIT_CUE_MS,
                resumed=self.stats["provider_connections"] > 1,
                # The model serving this connection (the fallback's, once switched): the
                # widget sets its playback rate per model.
                model=self._spoken_profile(self._start).model if self._start else None,
                phone_gain_db=self._profile.phone_gain_db,
                typed=True,  # words typed while voice is on join this conversation
                **self._demo_fields(),
            )
            self._connected.set()
            await self._greet(self._conn)
            stopped = asyncio.create_task(self._stopped.wait())
            reader = asyncio.create_task(self._read(self._conn))
            done, _ = await asyncio.wait({stopped, reader}, return_when=asyncio.FIRST_COMPLETED)
            stopped.cancel()
            if reader not in done:  # the visitor stopped
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, ModelError):
                    await reader
                return
            failure = reader.exception()
            await self._close_connection()
            if failure is None and not self._go_away_pending:
                # The provider closed normally without warning: treat as a drop.
                failure = ModelError("unavailable", "the provider closed the connection")
            if isinstance(failure, ModelError):
                self._note_error(failure)
                if failure.kind == "rejected" and self._handle is None:
                    self._end = "provider_error"
                    return
            elif failure is not None:
                raise failure
            failures = 0 if self._turn_finished_since_open else failures + 1
            if failures > self._max_reconnects:
                self._end = "provider_error"
                return
            # The turn in flight is cut short: store what was said of it.
            await self._finish_turn(final=True)
            await self._client.message("state", state="reconnecting")

    def _fall_back(self, error: ModelError, open_failures: int) -> bool:
        """Switch to the profile's fallback model after the primary failed to open twice in a
        row (unavailable, out of quota) or rejected the setup. Never for a slow reply, a drop
        or a GoAway: those reach here only as reconnects that opened. The next open is a
        fresh provider session rebuilt from the stored conversation (a resume handle does
        not cross models), so nothing is said again and no tool runs again."""
        if self._profile.fallback is None or self._on_fallback:
            return False
        refused = error.kind == "rejected"
        if not refused and not (
            error.kind in ("unavailable", "rate_limited") and open_failures >= 2
        ):
            return False
        self._on_fallback = True
        self._handle = None
        self.stats["fallback"] += 1
        logger.warning("voice fallback model", model=self._profile.fallback.model, after=error.kind)
        return True

    async def _open(self) -> RealtimeConnection:
        start = self._start
        assert start is not None
        self._go_away_pending = False
        self._turn_finished_since_open = False
        if self._handle:
            try:
                conn = await self._port.open(self._setup(start, self._handle))
                self.stats["provider_connections"] += 1
                self.stats["resumed"] += 1
                return conn
            except ModelError as error:
                # A handle can expire or be refused: rebuild from the application session.
                self._note_error(error)
                self._handle = None
        if self.stats["provider_connections"]:
            # Everything stored since this connection began is in the new context: first let
            # the storer finish the turns it holds (it takes the session's lease for each).
            await self._queued_turns()
            await self._store.join()
            try:
                start = self._start = await self._service.voice_start(
                    self._request.model_copy(update={"session_id": start.session.session_id}),
                    wait_s=REBUILD_LEASE_WAIT_S,
                    mode=self._mode,
                )
            except (SessionBusy, StateUnavailable, UnknownSession) as error:
                # Counted as a failed reconnect by _serve, like a provider that will not open.
                detail = f"session not ready: {type(error).__name__}"
                raise ModelError("unavailable", detail) from error
            self.stats["rebuilt"] += 1
        self._guides_told = {
            s.name for s in start.sections if s.kind == "store_guide" and s.included
        }
        conn = await self._port.open(self._setup(start, None))
        self.stats["provider_connections"] += 1
        return conn

    async def _greet(self, conn: RealtimeConnection) -> None:
        """The site's greeting, spoken first, on a conversation that has not started yet.
        The visitor switched the microphone on themselves, so the voice is expected; it is
        asked for in the model's own words (a read-out script sounds stiff), and only on the
        first provider connection (never again on a reconnect)."""
        start = self._start
        greeting = start.site.greeting if start else None
        if start is None or greeting is None or start.session.messages:
            return  # (history always holds a cue line; the session's own messages tell)
        if self.stats["provider_connections"] != 1:
            return
        line = getattr(greeting, start.lang) or greeting.en or greeting.ar
        if not line:
            return
        # The widget shows the greeting as its welcome card: this turn's words add no bubble.
        await self._client.message("greeting")
        await conn.send_note(
            "The visitor has just switched on the microphone and has not said anything yet. "
            "Greet them now, warmly and naturally, in at most two short sentences, in the "
            f"spirit of this greeting: «{line}». Then stop and let them speak."
        )

    def _setup(self, start: VoiceStart, resume: str | None) -> VoiceSetup:
        tools = list(start.tools)
        if start.surface.delegated:
            tools.append(declaration(start.surface.delegated))
        return VoiceSetup(
            system=start.system,
            history=start.history,
            tools=tools,
            profile=self._spoken_profile(start),
            resume=resume,
        )

    def _spoken_profile(self, start: VoiceStart) -> VoiceProfile:
        """The site's voice in the language the visitor chose: an English choice speaks
        English, not English with the site's Arabic accent conditioning. The speech language
        is fixed per provider connection: a switch during the call is told to the model (it
        speaks the new language) and a later reconnect opens with the new code."""
        profile = self._profile
        if self._on_fallback and (fallback := profile.fallback) is not None:
            profile = profile.model_copy(
                update={
                    "model": fallback.model,
                    "voice": fallback.voice,
                    "thinking": fallback.thinking,
                }
            )
        code = profile.language_code
        if self._lang == "en" and code and not code.startswith("en"):
            return profile.model_copy(update={"language_code": "en-US", "heard_words": ()})
        return profile

    async def _close_connection(self) -> None:
        conn, self._conn = self._conn, None
        self._connected.clear()
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()

    async def _read(self, conn: RealtimeConnection) -> None:
        async for event in conn.events():
            match event:
                case AudioOut(pcm=pcm):
                    turn = self._current()
                    now = time.monotonic()
                    if turn.tool_called is not None and turn.audio_after_tool is None:
                        turn.audio_after_tool = now
                    turn.audio_out_bytes += len(pcm)
                    self.stats["audio_out_bytes"] += len(pcm)
                    if turn.interrupted:
                        continue  # cut off by the visitor: the rest is never played
                    self._show_held(turn)  # every chunk: a filler may come before the search
                    if turn.first_audio is None:
                        turn.first_audio = now
                        if self._gate is not None:
                            self._gate.reset()
                            self._silenced.clear()
                            self._paused_s = 0.0
                        await self._client.message("state", state="speaking", turn_id=turn.turn_id)
                    self._playing = turn
                    seconds = len(pcm) / (2 * conn.output_rate)
                    starts = max(now, self._playing_until)
                    if self._gate is not None:
                        self._gate.playing(pcm, conn.output_rate, starts)
                    self._playing_until = starts + seconds
                    self._sent_at = now
                    await self._client.audio(pcm)
                case InputText(text=text):
                    if self._turn is not None and self._turn.interrupted:
                        self._next_heard.append(text)  # the words that interrupted
                    else:
                        turn = self._current()
                        turn.heard.append(text)
                        turn.last_heard = time.monotonic()
                        turn.first_heard = turn.first_heard or turn.last_heard
                    if self._delegations is not None:
                        # Their words may end the wait for work an earlier turn asked for.
                        if self._next_heard:
                            self._delegations.heard("".join(self._next_heard), "")
                        elif self._turn is not None:
                            self._delegations.heard(self._turn.user_text, self._turn.turn_id)
                    await self._client.message("heard", text=text)
                case OutputText(text=text):
                    turn = self._current()
                    text = without_notes(turn, without_markup(turn, text), self._lang)
                    if text:
                        await self._show_words(turn, text)
                case ToolCalls(calls=calls):
                    turn = self._current()
                    await self._show_words(turn, done=True)
                    turn.tool_called = turn.tool_called or time.monotonic()
                    if self._delegations is not None:
                        for call in (c for c in calls if c.name == TOOL_NAME):
                            self._track(self._delegate(conn, turn, call, self._delegations))
                        calls = tuple(c for c in calls if c.name != TOOL_NAME)
                    if calls:
                        turn.tool_tasks.append(
                            asyncio.create_task(self._run_tools(conn, turn, calls))
                        )
                case ToolsCancelled(call_ids=ids):
                    if self._turn is not None:
                        self._turn.cancelled.update(ids)
                    for call_id in ids:
                        if self._delegations is not None and call_id in self._delegated_calls:
                            self._delegations.drop(self._delegated_calls[call_id], "provider")
                    self.stats["cancelled_calls"] += len(ids)
                case Interrupted():
                    turn = self._current()
                    if turn.interrupted:
                        continue  # the application already stopped this reply
                    await self._show_words(turn, done=True)
                    turn.interrupted = True
                    self.stats["interruptions"] += 1
                    await self._client.message("interrupted", turn_id=turn.turn_id)
                case GenerationDone():
                    turn = self._current()
                    await self._show_words(turn, done=True)
                    turn.generation_done = time.monotonic()
                    if not turn.interrupted:  # still playing, but every product is named
                        self._show_held(turn, done=True)
                case TurnDone():
                    done = self._turn
                    if done is not None:
                        await self._show_words(done, done=True)
                    await self._finish_turn()
                    if done is not None and done.markup:
                        self.stats["markup_replies"] += 1
                        if done.wrote_call and done.tool_called is None:  # ask for the call
                            await conn.send_note(MARKUP_NOTE)
                    self._turn_finished_since_open = True
                    if self._go_away_pending:
                        return  # reconnect now, between turns, with the handle
                case VoiceUsage():
                    self._add_usage(event)
                case Resumable(handle=handle):
                    self._handle = handle
                case GoAway():
                    self._go_away_pending = True
                    self.stats["go_away"] += 1

    # --- turns ------------------------------------------------------------------------

    async def _show_words(self, turn: _Turn, text: str = "", *, done: bool = False) -> None:
        """The next words of the reply, shown and kept with product names as the shop writes
        them. A name still being said waits for its next words; `done`: none will come."""
        assert self._start is not None
        text, turn.name_open = turn.name_open + text, ""
        if not text:
            return
        if (names := self._service.written_names(self._start.site.site_id)) is not None:
            text, turn.name_open = names.write_open(text, done=done)
        if not text:
            return
        turn.said.append(text)
        if not turn.interrupted:
            self._show_held(turn)
        # With its turn: the browser shows the words once that turn is heard.
        await self._client.message("said", text=text, turn_id=turn.turn_id)

    def _current(self) -> _Turn:
        if self._turn is None:
            self._turn = _Turn(turn_id=uuid.uuid4().hex[:16], started=time.monotonic())
            self._turn.heard, self._next_heard = self._next_heard, []
        return self._turn

    async def _run_tools(
        self, conn: RealtimeConnection, turn: _Turn, calls: tuple[ToolCall, ...]
    ) -> None:
        """The provider's calls through the turn's ToolRunner; results back to the model."""
        start = self._start
        assert start is not None
        if turn.tools is None:
            turn.tools, turn.dispatcher = await self._service.voice_tools(
                start, turn.user_text, self.shop_cart
            )
            if turn.tools is not None:
                self._observe(turn)
        replies: Sequence[ToolReply]
        if turn.tools is None:  # none was offered: the model made the name up, and waits
            replies = [ToolReply(c.id, c.name, {"error": {"code": "unknown_tool"}}) for c in calls]
        else:
            replies = await turn.tools(calls)
            if asks(turn.reply_text):
                replies = [_already_asked(r) for r in replies]
        wanted = [r for r in replies if r.call_id not in turn.cancelled]
        if (
            wanted
            and self._conn is conn
            and (advice := await self._new_guides(turn, "tool result"))
        ):
            # With the result, so that the answer about to be spoken already follows it.
            first = wanted[0]
            wanted[0] = replace(first, content={**first.content, "store_guide": advice})
        if wanted and self._conn is conn:
            with contextlib.suppress(ModelError):
                await conn.send_tool_replies(wanted)

    # --- delegated work -------------------------------------------------------------------

    def _track(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    async def _delegate(
        self, conn: RealtimeConnection, turn: _Turn, call: ToolCall, delegations: Delegations
    ) -> None:
        """One `delegate` call, from the request to its result being given to the model."""
        self.stats["delegations"] += 1
        self._spawn(self._client.message("tool", name=TOOL_NAME, status="started"))
        if not turn.user_text:
            await asyncio.sleep(WORDS_GRACE_S)
        words = turn.user_text
        job = delegations.begin(
            call.arguments,
            turn_id=turn.turn_id,
            words=words,
            shop_cart=self.shop_cart,
            on_ui=lambda commands: self._send_ui(turn, commands),
        )
        if isinstance(job, Repeat) and not turn.user_text:
            await asyncio.sleep(REPEAT_WORDS_S)
            if turn.user_text:  # the visitor did speak: decide again with their words
                words = turn.user_text
                job = delegations.begin(
                    call.arguments,
                    turn_id=turn.turn_id,
                    words=words,
                    shop_cart=self.shop_cart,
                    on_ui=lambda commands: self._send_ui(turn, commands),
                )
        if isinstance(job, Repeat):
            await self._answer_repeat(conn, call, job.of)
            return
        if isinstance(job, DelegatedResult):
            await self._reply(conn, call, job, "idle")
            self._spawn(self._client.message("tool", name=TOOL_NAME, status=job.status))
            return
        turn.delegations.append(job.request.request_id)
        self._delegated_calls[call.id] = job
        filler = asyncio.create_task(self._filler(conn, turn, call, job, words))
        try:
            result = await delegations.result(job)
        finally:
            filler.cancel()
            self._delegated_calls.pop(call.id, None)
        await self._visitor_speaking(turn)
        if not job.current and result.status != "cancelled":
            result = result.model_copy(update={"status": "stale"})
        delivered = False
        if job.current:
            delivered = await self._reply(conn, call, result, "idle")
            if not delivered:
                delivered = await self._deliver_later(job, result)
        if delivered:
            self._answered_on[job.request.request_id] = self._conn
            self._given.append([fact.data for fact in result.facts])
            self._given.append(result.recommendation)
        else:
            self.stats["stale_results"] += 1
            # Close the call without a word: the model must not bring it up.
            await self._reply(conn, call, result, "silent")
        delegations.finish(job, result, delivered=delivered)
        self._spawn(self._client.message("tool", name=TOOL_NAME, status=result.status))
        if self._demo:
            self._spawn(
                self._client.message(
                    "execution",
                    path=result.path,
                    role=result.role,
                    specialist=result.specialist,
                    model_tier=result.model_tier,
                    escalation=result.escalation,
                    reason=job.decision.reason if job.decision else None,
                    status=result.status,
                    dropped=job.dropped,
                    ms=round(((job.finished_at or time.monotonic()) - job.asked_at) * 1000),
                )
            )

    async def _answer_repeat(self, conn: RealtimeConnection, call: ToolCall, job: Job) -> None:
        """Close a repeated request without running it. Silently: the visitor hears the first
        one's answer once. Only a new provider connection, which never saw that answer, gets
        it again."""
        self.stats["repeated_requests"] += 1
        result, status = job.result, "ok"
        given = self._answered_on.get(job.request.request_id)
        if result is not None and job.current and given is not None and given is not conn:
            if await self._reply(conn, call, result, "idle"):
                self._answered_on[job.request.request_id] = conn
        else:
            status = "already_answered" if result is not None else "already_running"
            with contextlib.suppress(ModelError):
                await conn.send_tool_replies(
                    [ToolReply(call.id, call.name, {"status": status}, when="silent")]
                )
        self._spawn(self._client.message("tool", name=TOOL_NAME, status=status))

    async def _filler(
        self, conn: RealtimeConnection, turn: _Turn, call: ToolCall, job: Job, words: str
    ) -> None:
        """One short, true acknowledgement when the wait is long and nobody has spoken. The
        model often says it itself before or just after the call: then that was it."""
        await asyncio.sleep(self._service.execution.filler_after_s)
        if turn.first_audio is not None:
            job.filler_at = turn.first_audio
            return
        if not job.current or self._sent_at > job.asked_at:
            return
        body = {"status": "working", "say": FILLERS[self._lang]}
        job.filler_at = time.monotonic()
        self.stats["fillers"] += 1
        with contextlib.suppress(ModelError):
            await conn.send_tool_replies(
                [ToolReply(call.id, call.name, body, when="idle", final=False)]
            )

    async def _visitor_speaking(self, asked: _Turn) -> None:
        """Hold a result back while the visitor is in the middle of saying something."""
        until = time.monotonic() + SPEAKING_MAX_S
        while time.monotonic() < until:
            turn = self._turn
            if turn is None or turn is asked or turn.last_heard is None or turn.first_audio:
                return
            left = turn.last_heard + SPEAKING_TAIL_S - time.monotonic()
            if left <= 0:
                return
            await asyncio.sleep(min(left, 0.1))

    async def _reply(
        self,
        conn: RealtimeConnection,
        call: ToolCall,
        result: DelegatedResult,
        when: Literal["idle", "silent"],
    ) -> bool:
        """Answer the call on the connection it came from; False if that one is gone."""
        if self._conn is not conn:
            return False
        content = self._presented(result) if when == "idle" else {"status": result.status}
        try:
            await conn.send_tool_replies([ToolReply(call.id, call.name, content, when=when)])
        except ModelError:
            return False
        return True

    def _presented(self, result: DelegatedResult) -> dict[str, Any]:
        """The result as the model reads it. The card is on the visitor's screen before the
        result gets here: one already answered is told as its outcome, not as still open."""
        values = [value for fact in result.facts for value in fact.data.values()]
        outcome = next((o for card, o in self._told.items() if card in values), None)
        if outcome is None:
            return result.for_presenter()
        return {"status": result.status, "card": outcome, "note": _card_news(outcome)}

    async def _deliver_later(self, job: Job, result: DelegatedResult) -> bool:
        """The provider connection changed while the work ran: the new one does not know the
        call, so the result goes to it as a note, if the visitor still waits for it."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._connected.wait(), RECONNECT_WAIT_S)
        conn = self._conn
        if conn is None or not job.current:
            return False
        note = json.dumps(
            {"earlier_request": job.request.task} | self._presented(result), ensure_ascii=False
        )
        try:
            await conn.send_note(f"[Result of the delegated request, not the visitor] {note}")
        except ModelError:
            return False
        return True

    def _demo_fields(self) -> dict[str, Any]:
        if not self._demo or self._start is None:
            return {}
        surface = self._start.surface
        return {"execution": {"mode": surface.mode, "reason": surface.reason}}

    def _observe(self, turn: _Turn) -> None:
        tools, dispatcher = turn.tools, turn.dispatcher
        assert tools is not None

        def started(call: ToolCall) -> None:
            self._spawn(self._client.message("tool", name=call.name, status="started"))

        def finished(execution: ToolExecution) -> None:
            self._spawn(self._client.message("tool", name=execution.name, status=execution.status))
            if dispatcher:
                self._send_ui(turn, dispatcher.on_events(execution.events))

        tools.on_started.append(started)
        tools.on_finished.append(finished)

    def _show_held(self, turn: _Turn, final: bool = False, done: bool = False) -> None:
        """Send the listing that waited for the reply's sound or words, if one did."""
        if turn.dispatcher is not None:
            turn.dispatcher.asked = turn.user_text
            self._send_ui(turn, turn.dispatcher.on_speech(turn.reply_text, final, done))

    def _send_ui(self, turn: _Turn, commands: list[UICommand]) -> None:
        if not commands:
            return
        seq = len(turn.commands)
        turn.commands.extend(commands)
        payload = [c.model_dump(mode="json") for c in commands]
        self._spawn(self._client.message("ui", turn_id=turn.turn_id, seq=seq, commands=payload))

    def _spawn(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        task.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def _finish_turn(self, *, final: bool = False) -> None:
        turn, self._turn = self._turn, None
        if turn is None:
            return
        for task in turn.tool_tasks:
            if final and not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, ModelError):
                await task
        self.stats["turns"] += 1
        if turn.user_text:
            self._said.append(turn.user_text)
        if not turn.interrupted:  # talked over: their page must not move for the old answer
            self._show_held(turn, final=True)  # nothing more is said: shown, unless it asked
        await self._client.message("turn_done", turn_id=turn.turn_id, interrupted=turn.interrupted)
        self._queue(turn)
        if not final:
            await self._tell_guides(turn)
        await self._point_to_language_button(turn, final)
        for text in self._typed_echo:  # typed over this reply: shown after its end, in order
            await self._client.message("heard", text=text)
        self._typed_echo.clear()

    async def _new_guides(self, turn: _Turn, by: str) -> str:
        """The store's guides for what they said that this connection does not have yet."""
        if self._start is None or not turn.user_text:
            return ""
        said = self._said if turn is not self._turn else [*self._said, turn.user_text]
        chosen = await self._service.voice_guides(self._start, said)
        new = [c for c in chosen if c.guide.key not in self._guides_told]
        for guide, why in new:
            self._guides_told.add(guide.key)
            self.stats["guides"].append([self.stats["turns"], guide.key, why, by])
        return "\n\n".join(guide.text for guide, _ in new)

    async def _tell_guides(self, turn: _Turn) -> None:
        """A turn that used no tool gives the model its subject's guide afterwards: too late
        for the answer just spoken, in time for the next one on the same subject."""
        # A note cuts a reply being generated: none is, unless the visitor already spoke again.
        if self._conn is None or self._turn is not None:
            return
        if advice := await self._new_guides(turn, "next turn"):
            with contextlib.suppress(ModelError):
                await self._conn.add_context(guide_note(advice))

    async def _point_to_language_button(self, turn: _Turn, final: bool) -> None:
        """The prompt's rule alone was not followed in Arabic calls. Four words at least: a
        model name ("iPhone 17 Pro") is not a sentence in English."""
        if final or self._button_told or len(turn.user_text.split()) < 4:
            return
        if not in_other_language(turn.user_text, self._lang):
            return
        self._button_told = True
        # A note cuts a reply being generated: none is, unless the visitor already spoke again.
        if "EN" in turn.reply_text or self._conn is None or self._turn is not None:
            return
        with contextlib.suppress(ModelError):
            await self._conn.add_context(language_button_note(self._lang))

    def _queue(self, turn: _Turn) -> None:
        """Hand a finished turn to the storer, in order. With app-owned barge-in a turn whose
        audio is still playing waits until it has played or been cut, so that what is
        stored is what the visitor heard."""
        earlier = self._queued

        async def queue() -> None:
            if earlier is not None:
                await earlier
            while (
                self._playing is turn
                and not self._silenced.is_set()
                and (left := self._audible_s()) > 0
            ):
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._silenced.wait(), left)
            self._store.put_nowait(turn)

        if earlier is None and not (self._gate is not None and self._playing is turn):
            self._store.put_nowait(turn)
            return
        self._queued = asyncio.create_task(queue())

    async def _queued_turns(self) -> None:
        if self._queued is not None:
            await self._queued
            self._queued = None

    def _add_usage(self, usage: VoiceUsage) -> None:
        # Usage comes with turn-complete or just after it: it counts for the session and,
        # when the turn is still open, for that turn.
        if self._turn is not None:
            self._turn.usage.append(usage)
        for key in ("input_tokens", "output_tokens", "input_audio_tokens", "output_audio_tokens"):
            self.stats[key] += getattr(usage, key)
        self.stats["cost_usd"] = round(self.stats["cost_usd"] + self._pricing.cost_usd(usage), 6)

    async def _store_turns(self) -> None:
        """Store finished turns one at a time, in the order they finished."""
        start = self._start
        assert start is not None
        while (turn := await self._store.get()) is not None:
            try:
                await self._store_turn(start, turn)
            except Exception:  # never let the storer die: a rebuild waits on its queue
                logger.exception("voice turn record failed")
            finally:
                self._store.task_done()
        self._store.task_done()

    async def _store_turn(self, start: VoiceStart, turn: _Turn) -> None:
        now = datetime.now(UTC)
        messages = []
        calls = turn.tools.executions if turn.tools else ()
        words = kept_words(turn.user_text, calls)
        if words:
            messages.append(SessionMessage(role="user", content=words, channel="voice", at=now))
        said = turn.reply_text
        if turn.heard_bytes is not None and turn.audio_out_bytes:
            # Store what the visitor heard, not what the model went on to generate (the
            # transcript cut at the share of the generated audio that was played).
            said = heard_part(said, turn.heard_bytes / turn.audio_out_bytes)
        if said:
            reply = said + (" …" if turn.interrupted else "")
            messages.append(
                SessionMessage(role="assistant", content=reply, channel="voice", at=now)
            )
        stored = False
        if messages:
            try:
                stored = await self._service.voice_append(start.session.key, messages)
            except Exception as error:  # the next turns are still served and stored
                logger.warning("voice turn not stored", error=type(error).__name__)
        self.stats["stored"] += int(stored)
        if turn.dispatcher is not None:
            await self._service.remember_recommendation(
                start.session.key,
                turn.turn_id,
                turn.dispatcher.recommended,
                turn.dispatcher.page,
                words=words,
                calls=calls,
                heard=said,
            )
        self._record_turn(turn, stored)

    # --- records ----------------------------------------------------------------------

    def _note_error(self, error: ModelError) -> None:
        self.stats["errors"].append(error.kind)
        logger.warning("voice provider error", error_kind=error.kind, detail=error.detail[:200])

    def _record_turn(self, turn: _Turn, stored: bool) -> None:
        start = self._start
        assert start is not None
        usage = turn.usage
        tools = turn.tools
        served = self._spoken_profile(start)  # the fallback's model and voice, once switched
        self._record(
            VoiceTurnRecord(
                at=datetime.now(UTC),
                turn_id=turn.turn_id,
                connection_id=self.connection_id,
                session_id=start.session.session_id,
                site_id=start.site.site_id,
                model_id=served.model,
                voice=served.voice,
                prompt_version=start.prompt_version,
                interrupted=turn.interrupted,
                stored=stored,
                heard_chars=len(turn.user_text),
                heard_pieces=len(turn.heard),
                heard_span_ms=_ms(turn.first_heard, turn.last_heard),
                said_chars=len(turn.reply_text),
                last_heard_to_first_audio_ms=_ms(turn.last_heard, turn.first_audio),
                turn_ms=_ms(turn.started, time.monotonic()) or 0.0,
                audio_out_ms=round(turn.audio_out_bytes / 48, 1),
                tool_silence_ms=_ms(turn.tool_called, turn.audio_after_tool),
                spoke_before_tool=(
                    None
                    if turn.tool_called is None
                    else turn.first_audio is not None and turn.first_audio < turn.tool_called
                ),
                input_tokens=sum(u.input_tokens for u in usage) if usage else None,
                output_tokens=sum(u.output_tokens for u in usage) if usage else None,
                cost_usd=round(sum(self._pricing.cost_usd(u) for u in usage), 6) if usage else None,
                tool_calls=[
                    ToolCallRecord(
                        round=e.round,
                        call_id=e.call_id,
                        name=e.name,
                        status=e.status,
                        args=recorded_args(e.args),
                        error=e.error,
                        ms=e.ms,
                        result_tokens=e.result_tokens,
                    )
                    for e in (tools.executions if tools else [])
                ],
                cancelled_calls=sorted(turn.cancelled),
                execution_mode=start.surface.mode,
                delegations=turn.delegations,
                unsupported_numbers=(
                    len(unsupported_numbers(turn.reply_text, self._given, self._said))
                    if self._given
                    else None
                ),
                events=[event_record(e) for e in (tools.events if tools else [])],
                ui_commands=[
                    UICommandRecord(type=c.type, product_ids=command_ids(c)) for c in turn.commands
                ],
            )
        )

    def _record_session(self) -> None:
        start = self._start
        if start is None:
            return
        s = self.stats
        served = self._spoken_profile(start)  # the fallback's model and voice, once switched
        self._record(
            VoiceSessionRecord(
                at=datetime.now(UTC),
                connection_id=self.connection_id,
                session_id=start.session.session_id,
                site_id=start.site.site_id,
                model_id=served.model,
                voice=served.voice,
                interruption=self._profile.interruption,
                end=self._end,
                execution_mode=start.surface.mode,
                execution_reason=start.surface.reason,
                seconds=round(time.monotonic() - self._opened, 1),
                backchannels_version=BACKCHANNELS_VERSION if self._words else None,
                **{k: s[k] for k in VoiceSessionRecord.COUNTERS},
                errors=list(s["errors"]),
            )
        )


async def _close_words(stream: SttStream) -> None:
    with contextlib.suppress(ModelError):
        await stream.close()


def _gist(page: PageState | None, *, checkout: bool) -> str | None:
    told = _PAGE_GIST | {"checkout"} if checkout else _PAGE_GIST
    if page is None:
        return None
    opened = page.quick_view and (page.quick_view.product_id, page.quick_view.variant_id)
    compared = page.comparison and page.comparison.product_ids
    return f"{page.model_dump_json(include=told)}|{opened}|{compared}"


def _ms(start: float | None, end: float | None) -> float | None:
    if start is None or end is None:
        return None
    return round((end - start) * 1000, 1)
