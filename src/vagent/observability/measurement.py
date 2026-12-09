"""Runtime measurement records for the append-only benchmark ledger.

The ledger is JSONL: one self-describing record per line, never rewritten, so runs from
different commits can be compared later. `schema_version` and `kind` let later record
types (turn traces, token and cost records) share the same file style.
"""

import fcntl
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from vagent.domain.turns import Message, UIAck, Usage


class ResourceSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["resource_snapshot"] = "resource_snapshot"
    # Commit time of the measured code (not the wall clock), so records line up with history.
    commit_time: datetime
    git_sha: str
    git_dirty: bool
    service: str
    version: str
    environment: str
    python: str
    platform: str
    startup_to_ready_ms: float
    startup_cpu_s: float
    idle_rss_mb: float
    idle_cpu_percent: float
    idle_window_s: float
    clean_shutdown: bool


class SectionRecord(BaseModel):
    """One context section of a turn: where it came from, how trusted, its size. No text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    kind: str
    source: str
    trust: str
    stability: str
    tokens: int
    offered_tokens: int
    included: bool
    trimmed: str | None = None
    messages: int | None = None


class SummaryRecord(BaseModel):
    """A summary attempt on a turn: what it folded, cost and saved (estimated tokens)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    folded_messages: int
    tokens_before: int
    tokens_after: int
    model_id: str
    ms: float
    usage: Usage | None = None
    cost_usd: float | None = None
    error_kind: str | None = None


class ToolCallRecord(BaseModel):
    """One tool call of a turn. Validated arguments are kept (they are short filter values
    derived from the visitor's words); results are not, only their size."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    round: int
    call_id: str
    name: str
    status: str
    args: dict[str, Any] | None
    error: str | None
    ms: float
    result_tokens: int
    # Free-text search only: the evidence pack (ids, ranks, provenance) and every ladder
    # stage (query forms, filters, candidates, fusion, latencies). No unit text.
    retrieval: dict[str, Any] | None = None


class EventRecord(BaseModel):
    """A verified DomainEvent of the turn: its kind and the products it is about."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    product_ids: list[str] = []


class UICommandRecord(BaseModel):
    """A UI command sent for the turn: its type and target products."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: str
    product_ids: list[str] = []
    # event: from a verified DomainEvent; reply_names: a highlight of verified or visible
    # products the reply named (see docs/AUTHORITY.md).
    source: str = "event"


class TurnText(BaseModel):
    """What the visitor wrote and what the agent answered.

    It travels with a TurnRecord in memory only (the field is excluded from the ledger
    line), so a tracing backend can show it where the deployment's privacy terms allow.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    message: str
    reply: str | None = None


class TurnRecord(BaseModel):
    """One line per text turn, successful or not. Counts, ids and timings only: no message text.

    Schema 2 (P2) adds the session and the context composition: the policy that built it,
    each section with its source, trust and estimated tokens, the estimate method (so the
    estimate can be compared with the tokens the provider reports) and any summary made.
    Schema 3 (P3) adds the page context (source, format, size, visible ids) and says where
    the usage came from: with the reply (`provider`), after it
    (`provider_late`, written once it arrived) or not at all (`missing`, with the reason).
    Schema 4 (P3) adds tools: the tool set offered (version, schema tokens), every call,
    and the latency breakdown of a tool turn (all in ms from the model call's start):
    `tool_decision_ms` until the first calls arrived, `tool_exec_ms` spent running them,
    `model_resume_ms` from the last results until the next visible text. It also lists the
    verified events and the UI commands they produced, so every page change the agent
    caused traces back to an event.
    Schema 5 (P4) adds, on each free-text search call, the retrieval trace and its evidence
    pack (see ToolCallRecord.retrieval).
    Schema 6 (P10) adds routing: the role that answered, how it was chosen (rule, previous
    role, model, default, or a single-role site), the rule's cue, the classification time
    when a model chose, and the role's model tier.
    Schema 7 (P11) adds delegated voice work: the delegation a turn served, its execution
    path, why, and the specialist that answered.
    Schema 8 (P12) adds `fallback_from`: the backup model answered, because the first one
    failed this way (that failure is a record of its own, same turn id) or was resting.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[8] = 8
    kind: Literal["turn"] = "turn"
    at: datetime
    turn_id: str
    request_id: str | None
    session_id: str
    session_new: bool
    site_id: str
    prompt_version: str
    prompt_sha: str  # core + site template + overlay
    overlay_version: str | None = None
    context_policy: str
    model_profile: str
    route: str
    protocol: str
    lane: str
    model_id: str
    reported_model: str | None = None
    stored_messages: int  # unsummarized messages in the session before this turn
    recent_messages: int
    message_chars: int
    token_estimate_method: str
    estimated_input_tokens: int
    static_tokens: int
    session_tokens: int
    turn_tokens: int
    sections: list[SectionRecord]
    summary: SummaryRecord | None = None
    # The visitor's page: sent with the turn (request), reused from the session, given as
    # evaluation text, or none; its rendered size and the product ids listed.
    page_source: Literal["request", "session", "text", "none"] = "none"
    page_format: str | None = None
    page_tokens: int | None = None
    page_bytes: int | None = None
    page_items: int | None = None
    page_ids: list[str] = []
    tools_version: str | None = None  # None: no tools offered
    tool_schema_tokens: int | None = None
    tool_rounds: int = 0
    tool_calls: list[ToolCallRecord] = []
    role: str = "general"
    route_source: str = "single"
    route_cue: str | None = None
    route_ms: float | None = None
    model_tier: str = "cheap"
    fallback_from: str | None = None
    # A turn that served delegated voice work (None: an ordinary turn).
    delegation_id: str | None = None
    execution_path: str | None = None
    execution_reason: str | None = None
    escalation: str | None = None
    specialist: str | None = None
    tool_decision_ms: float | None = None
    tool_exec_ms: float | None = None
    model_resume_ms: float | None = None
    model_calls: int | None = None
    # What the turn verified, and what it asked the page to do (InteractionDispatcher).
    events: list[EventRecord] = []
    ui_commands: list[UICommandRecord] = []
    outcome: Literal["ok", "error", "pending"] = "pending"
    error_kind: str | None = None
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cost_usd: float | None = None
    usage_source: Literal["provider", "provider_late", "missing"] | None = None
    usage_missing_reason: str | None = None
    ttft_ms: float | None = None
    generation_ms: float | None = None
    model_ms: float | None = None
    connect_ms: float | None = None
    turn_ms: float | None = None
    reply_chars: int | None = None
    # Never serialized: the ledger keeps counts and ids, not visitor text.
    text: TurnText | None = Field(default=None, exclude=True)


class UIAckRecord(BaseModel):
    """The widget's report on a turn's page commands: executed, failed, rejected, stale."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["ui_ack"] = "ui_ack"
    at: datetime
    turn_id: str
    session_id: str
    site_id: str
    acks: list[UIAck]

    @field_serializer("acks")
    def _compact(self, acks: list[UIAck]) -> list[dict[str, Any]]:
        # The product facts (shown, missing, policy) exist only for product commands.
        extra = {"shown", "missing", "policy", "cards_visible", "timing", "final", "surface"}
        return [
            {k: v for k, v in a.model_dump(mode="json").items() if k not in extra or v is not None}
            for a in acks
        ]


class CartEffectRecord(BaseModel):
    """One confirm click on a cart offer and what it did (the only cart-changing effect)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["cart_effect"] = "cart_effect"
    at: datetime
    session_id: str
    site_id: str
    proposal_id: str
    idempotency_key: str
    status: str  # a ConfirmStatus (domain/cart.py)
    sku: str | None = None
    quantity: int | None = None
    unit_price: float | None = None
    detail: str | None = None


class VoiceTurnRecord(BaseModel):
    """One spoken exchange of a voice connection. Counts, ids and timings: no words, no audio.

    `last_heard_to_first_audio_ms` is the server's view: from the last transcript piece of
    the visitor's words to the model's first audio. The visitor's view (end of speech to
    first sound) is measured in the browser and by the evaluation runner.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["voice_turn"] = "voice_turn"
    at: datetime
    turn_id: str
    connection_id: str
    session_id: str
    site_id: str
    model_id: str
    voice: str
    prompt_version: str
    interrupted: bool
    stored: bool
    heard_chars: int
    # How the provider delivered the visitor's words: in how many pieces, and from the first
    # piece to the last (one piece, 0 ms: all at once after they stopped, no live words).
    heard_pieces: int = 0
    heard_span_ms: float | None = None
    said_chars: int
    last_heard_to_first_audio_ms: float | None
    turn_ms: float
    audio_out_ms: float
    # Spoken wait: silence the visitor heard from the model's first tool call to the next
    # audio, and whether the model had already said something (a short "one moment") first.
    tool_silence_ms: float | None = None
    spoke_before_tool: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    tool_calls: list[ToolCallRecord] = []
    cancelled_calls: list[str] = []
    # How this connection executes work, the delegated work the turn asked for, and how many
    # numbers the spoken reply had that no delegated result nor the visitor gave (None: no
    # result had been given yet). A floor: numbers spoken as words are not seen.
    execution_mode: str = "direct"
    delegations: list[str] = []
    unsupported_numbers: int | None = None
    events: list[EventRecord] = []
    ui_commands: list[UICommandRecord] = []


class DelegationAttempt(BaseModel):
    """One model run for a delegated task. Its own turn record has the details."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    turn_id: str | None
    model_tier: str
    model_id: str | None
    ms: float
    model_calls: int | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    error: str | None = None


class DelegationRecord(BaseModel):
    """One piece of work a voice front delegated: why it went where it went, what it cost and
    how it ended. Ids, counts and timings: neither the task's words nor its facts.

    `ms` runs from the front's call to the result; `filler_ms` to the moment the visitor was
    told a check is running; `cancel_ms` from the decision to drop the job to its end.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["delegation"] = "delegation"
    at: datetime
    delegation_id: str
    turn_id: str  # the voice turn that asked
    connection_id: str
    tenant_id: str
    site_id: str
    session_id: str
    generation: int
    mode: str
    capability: str
    path: str
    reason: str | None
    role: str
    specialist: str | None
    model_tier: str
    escalation: str | None
    status: str
    delivered: bool  # the result reached the front's model
    confidence: str
    errors: list[str] = []
    evidence_ids: list[str] = []
    workflow_id: str | None = None
    attempts: list[DelegationAttempt] = []
    tools: list[str] = []
    cost_usd: float | None = None
    ms: float
    filler_ms: float | None = None
    dropped: str | None = None
    cancel_ms: float | None = None


class CascadeTurnRecord(BaseModel):
    """One spoken turn of the cascade lane: its components and stage timings, no words.

    The text turn inside it has its own TurnRecord (model, tools, tokens, cost). Timings are
    the server's view: `heard` is when the STT finished the utterance, `reply` when the turn
    had its answer, `first_audio` when the first speech was sent to the browser.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["cascade_turn"] = "cascade_turn"
    at: datetime
    turn_id: str
    connection_id: str
    session_id: str
    site_id: str
    stt_model: str
    stt_language: str
    keyterms: int
    keyterms_version: str | None = None  # speech.keyterms_version of the list sent
    # The STT gave the utterance's start time: talk over the agent was judged by it, not
    # by when the utterance arrived.
    stt_start_times: bool = False
    tts_model: str
    tts_voice: str | None  # None: the provider's own voice for the language
    heard_chars: int
    said_chars: int
    # End of the visitor's speech (the STT final's end time) to that final: endpointing and
    # transcription. None when the STT gives no times.
    speech_end_to_heard_ms: float | None = None
    heard_to_reply_ms: float | None  # the whole reply written
    # The reply is spoken sentence by sentence as it is written: its first text, and its
    # first sentence released for speech (after any tool result it follows).
    heard_to_first_text_ms: float | None = None
    heard_to_first_sentence_ms: float | None = None
    stream_matches_reply: bool = True  # what was spoken came from the stored reply's text
    reply_to_first_audio_ms: float | None  # negative: speech began before the reply was whole
    heard_to_first_audio_ms: float | None
    # From the takeover that led to this turn to its first audio (None: no takeover).
    takeover_to_first_audio_ms: float | None = None
    audio_out_ms: float
    heard_ms: float  # of the reply's audio, played before the end or a takeover
    interrupted: bool
    # Word evidence for barge-in (interruption.is_backchannel), the lexicon it used, and how
    # long each backchannel over this reply kept the agent paused before it went on.
    barge_in_words: bool = False
    backchannels_version: str | None = None
    backchannel_pause_ms: list[float] = []


class VoiceSessionRecord(BaseModel):
    """One voice connection from the browser, from open to close."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    COUNTERS: ClassVar[tuple[str, ...]] = (
        "turns",
        "stored",
        "interruptions",
        "barge_ins_rejected",
        "barge_ins_forwarded",
        "backchannels",
        "side_stt_s",
        "cancelled_calls",
        "delegations",
        "fillers",
        "stale_results",
        "repeated_requests",
        "provider_connections",
        "resumed",
        "rebuilt",
        "go_away",
        "fallback",
        "page_events",
        "page_stale",
        "page_notes",
        "audio_in_bytes",
        "audio_out_bytes",
        "input_tokens",
        "output_tokens",
        "input_audio_tokens",
        "output_audio_tokens",
        "cost_usd",
    )

    schema_version: Literal[1] = 1
    kind: Literal["voice_session"] = "voice_session"
    at: datetime
    connection_id: str
    session_id: str
    site_id: str
    model_id: str
    voice: str
    # Who decided interruptions: "provider" (its turn detection) or "app" (the barge-in gate).
    interruption: str = "provider"
    # Which work the model did itself and which it delegated, and why (execution.Surface).
    execution_mode: str = "direct"
    execution_reason: str | None = None
    end: str
    seconds: float
    turns: int
    stored: int
    interruptions: int
    # App-owned barge-in: speech over the agent that was too short to take over.
    barge_ins_rejected: int = 0
    # Undecided speech at the end of the agent's audio, given to the provider, not dropped.
    barge_ins_forwarded: int = 0
    # Word evidence (barge_in_words): held speech its words showed to be a backchannel, and
    # the seconds of held speech sent to the side speech-to-text.
    backchannels: int = 0
    side_stt_s: float = 0.0
    backchannels_version: str | None = None
    cancelled_calls: int
    delegations: int = 0
    fillers: int = 0  # acknowledgements the application timed
    stale_results: int = 0  # delegated results the visitor had moved on from
    repeated_requests: int = 0  # asked again with nothing new from the visitor: not run
    provider_connections: int
    resumed: int
    rebuilt: int
    go_away: int
    fallback: int = 0  # 1: the profile's fallback model served after the primary failed
    # The browser's page reports, those too old to use, and the times the model was told.
    page_events: int = 0
    page_stale: int = 0
    page_notes: int = 0
    audio_in_bytes: int
    audio_out_bytes: int
    input_tokens: int
    output_tokens: int
    input_audio_tokens: int
    output_audio_tokens: int
    cost_usd: float
    errors: list[str] = []


class VoiceClientMetric(BaseModel):
    """Timings the browser measured for a turn: what the visitor actually heard."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["voice_client"] = "voice_client"
    at: datetime
    connection_id: str
    session_id: str
    turn_id: str | None = Field(default=None, max_length=32)
    # End of the visitor's speech (the browser's own level detector) to the first sound
    # played back.
    speech_end_to_playback_ms: float | None = Field(default=None, ge=0, le=60000)
    # The provider's interruption signal to silence in the speakers.
    interrupt_to_silence_ms: float | None = Field(default=None, ge=0, le=10000)
    # Visitor speech start (browser detector) to silence, when it interrupted the agent.
    speech_to_silence_ms: float | None = Field(default=None, ge=0, le=10000)
    # Socket audio: times the player ran dry mid-reply (the agent's audio came late).
    underruns: int | None = Field(default=None, ge=0, le=100000)
    echo_cancellation: bool | None = None
    output: str | None = Field(default=None, max_length=40)  # e.g. speaker, headphones
    # WebRTC only: audio of the agent the browser had to conceal (it came late or never)
    # since the previous turn, silence excluded: a choppy reply, as the visitor heard it.
    concealed_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    concealment_events: int | None = Field(default=None, ge=0, le=1_000_000)
    # WebRTC only: how the agent's audio reached the browser ("udp/host", "tcp/relay", ...):
    # TCP or a relay alone can make a reply choppy on a phone network.
    route: str | None = Field(default=None, max_length=40, pattern=r"^[a-z]{2,5}/[a-z]{2,6}$")
    # WebRTC: the browser's average jitter buffer delay for the agent's audio so far. Socket
    # audio: the player's lead (queued before it plays) after it last ran dry.
    jitter_buffer_ms: int | None = Field(default=None, ge=0, le=60000)
    # Whether the browser showed the visitor's words live while they spoke.
    live_caption: bool | None = None


class ContextRecord(BaseModel):
    """The exact text one turn (or voice connection) gave the model. Debugging only."""

    model_config = ConfigDict(frozen=True)

    at: datetime
    turn_id: str  # "voice:<session>" for a voice connection's opening context
    session_id: str
    site_id: str
    prompt_version: str
    context_policy: str
    budget_tokens: int
    estimated_tokens: int
    system: str
    messages: list[Message]
    sections: list[SectionRecord]


def append_record(path: Path, record: BaseModel) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as ledger:
        # Shared with the retention prune, which rewrites the file under the same lock.
        fcntl.flock(ledger, fcntl.LOCK_EX)
        ledger.write(record.model_dump_json() + "\n")


@dataclass(frozen=True)
class ProcessUsage:
    rss_bytes: int
    cpu_seconds: float  # user + system time since the process started


def read_process_usage(pid: int) -> ProcessUsage:
    """Read RSS and CPU time of a process from /proc (Linux only)."""
    rss_kib = next(
        int(line.split()[1])
        for line in Path(f"/proc/{pid}/status").read_text().splitlines()
        if line.startswith("VmRSS:")
    )
    # Fields after the parenthesised command name; utime and stime are fields 14 and 15.
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    ticks = int(stat[11]) + int(stat[12])
    return ProcessUsage(rss_bytes=rss_kib * 1024, cpu_seconds=ticks / os.sysconf("SC_CLK_TCK"))
