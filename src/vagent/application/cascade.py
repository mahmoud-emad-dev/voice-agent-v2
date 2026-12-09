"""CascadeSession: the cascade voice lane over the same channel as native voice.

browser audio -> STT stream -> finished utterance -> TurnService.handle (the typed turn's
own path: context, model, ToolRunner, services, page commands, storage) -> reply text,
sentence by sentence as the model writes it (`Sentences`: none released while a tool runs)
-> spoken form (application/spoken.py) -> TTS -> browser audio

It speaks the browser protocol of VoiceSession (ready, heard, said, state, ui, interrupted,
turn_done, closed), so the same widget and socket serve both lanes, plus `partial`: the
streaming STT's words so far, a live caption the browser replaces each time (a widget that
does not know it ignores it). It owns no business
behaviour: a spoken turn is a typed turn whose message came from STT and whose reply is
spoken. It owns the session like native voice does (`voice_active`): typed turns wait while
it is open, and its own turns pass `spoken_by` so they are stored on channel "voice".

Turn-taking. The STT provider's endpointing decides when an utterance is finished. An
utterance that began while the agent's audio played only starts a turn if the barge-in gate
saw a takeover (application/interruption.py); otherwise it was a backchannel, echo or nearby
talk and is dropped. "Began" is judged by the utterance's own place in the audio stream
when the STT gives it (its final arrives only after the end silence, often after the
agent stopped), else by the final's arrival. A takeover stops the agent's audio at once.
Utterances finished while a turn is still being answered are joined into the next turn.
The reply is stored once played, as far as the visitor heard it (a reply cut by a takeover
keeps its heard start and " …", as in native voice), so the next turn's context holds what
was said to the visitor, not what the model wrote.
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog

from vagent.application.interruption import (
    ANSWER_TAIL_S,
    BACKCHANNELS_VERSION,
    WORDS_WAIT_S,
    BargeInGate,
    asks,
    heard_part,
    word_decision,
)
from vagent.application.ports import ModelError
from vagent.application.speech import (
    Final,
    Partial,
    SttConfig,
    STTPort,
    SttStream,
    TTSPort,
    TtsVoice,
    keyterms_version,
)
from vagent.application.spoken import complete_sentences, first_chunk, spoken_form
from vagent.application.turn_service import SessionBusy, TurnService, VoiceStart
from vagent.application.voice import (
    MAX_TYPED_CHARS,
    PLAYBACK_TAIL_S,
    AudioBudget,
    EndReason,
    TypedBudget,
    VoiceClient,
)
from vagent.domain.page import PageState
from vagent.domain.sessions import SessionKey, SessionMessage
from vagent.domain.turns import (
    MAX_MESSAGE_CHARS,
    TextDelta,
    ToolFinished,
    ToolStarted,
    TurnEvent,
    TurnRequest,
    TurnStarted,
)
from vagent.observability.measurement import CascadeTurnRecord

logger = structlog.stdlib.get_logger("vagent.cascade")

# Speech rate used to estimate a reply's length while its audio is still arriving.
SPOKEN_CHARS_PER_S = 14.0


@dataclass(frozen=True)
class CascadeSetup:
    stt: SttConfig
    voice: TtsVoice
    barge_in_ms: int = 500
    barge_in_dbfs: float = -40.0
    pause_on_speech: bool = True  # as VoiceProfile.pause_on_speech
    # As VoiceProfile.barge_in_words: speech long enough to take over pauses the agent, and
    # its transcript decides: only a backchannel lets it go on, any other word takes over.
    barge_in_words: bool = False
    max_session_s: int = 600


class CascadeSession:
    def __init__(
        self,
        *,
        stt: STTPort,
        tts: TTSPort,
        service: TurnService,
        request: TurnRequest,
        setup: CascadeSetup,
        client: VoiceClient,
        record: Callable[[Any], None],
        speak_as: Callable[[str], str] = spoken_form,
    ) -> None:
        self._stt = stt
        self._tts = tts
        self._service = service
        self._request = request
        self._setup = setup
        self._client = client
        self._record = record
        self._speak_as = speak_as  # display text -> what the TTS is given
        self.connection_id = uuid.uuid4().hex[:16]
        self.shop_cart = request.shop_cart  # the storefront's cart token, as the browser updates it
        self.session_id: str | None = None
        self._start: VoiceStart | None = None
        self._key: SessionKey | None = None
        self._stream: SttStream | None = None
        self._gate = BargeInGate(
            rate=16000, min_speech_ms=setup.barge_in_ms, level_dbfs=setup.barge_in_dbfs
        )
        self._budget = AudioBudget()
        self._playing_until = 0.0
        self._paused_at: float | None = None  # the agent is paused while speech is undecided
        self._paused_s = 0.0  # paused time of the reply being spoken
        self._sent_s = 0.0  # seconds of audio sent to the STT stream
        self._audible_spans: list[list[float]] = []  # [from, to] in stream seconds
        self._took_over = False
        self._took_over_at: float | None = None  # the last takeover, for the next turn's timing
        self._awaiting_words: float | None = None  # long enough: its words decide (since)
        self._words_from_s = 0.0  # where that speech began, in stream seconds
        self._asking = False  # the reply being spoken ends with a question
        self._reply_end_s: float | None = None  # where its audio ends, in stream seconds
        self._timed = False  # the last utterance came with its start time (judged by it)
        # Utterances not yet answered: text, when its final came, and when its speech ended
        # (from the final's end in the stream; None when the STT gives no times).
        self._pending: list[tuple[str, float, float | None]] = []
        self._typed = TypedBudget()
        self._answering: asyncio.Task[None] | None = None
        self._speaking: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()
        self._notes: set[asyncio.Future[None]] = set()  # browser messages sent from sync code
        self._end: EndReason = "visitor"
        self.stats: dict[str, int] = {
            "turns": 0,
            "interruptions": 0,
            "dropped_utterances": 0,
            "backchannels": 0,
        }
        # Seconds the agent stayed paused, from "long enough" to a finished backchannel.
        self._backchannel_pauses: list[float] = []

    async def begin(self) -> VoiceStart:
        """Resolve the session (TurnService.voice_start); raises like it. Optional: `run`
        begins by itself when it was not called."""
        self._start = await self._service.voice_start(self._request)
        return self._start

    async def run(self) -> EndReason:
        start = self._start or await self.begin()
        session_id = self.session_id = start.session.session_id
        self._key = start.session.key
        active = self._service.voice_active
        active[session_id] = self.connection_id
        waits: list[asyncio.Task[Any]] = []
        try:
            self._stream = await self._stt.open(self._setup.stt)
            await self._client.message(
                "ready",
                session_id=session_id,
                connection_id=self.connection_id,
                input_rate=self._stream.rate,
                output_rate=self._tts.rate,
                max_session_s=self._setup.max_session_s,
                typed=True,  # words typed while voice is on join this conversation
            )
            reader = asyncio.create_task(self._read(self._stream))
            waits = [reader, asyncio.create_task(self._stopped.wait())]
            async with asyncio.timeout(self._setup.max_session_s):
                await asyncio.wait(waits, return_when="FIRST_COMPLETED")
            if reader.done() and (failure := reader.exception()) is not None:
                raise failure
        except TimeoutError:
            self._end = "session_cap"
        except ModelError as error:
            logger.warning("cascade provider error", error_kind=error.kind)
            self._end = "provider_error"
        except Exception:
            logger.exception("cascade connection failed")
            self._end = "state_error"
        finally:
            for task in [*waits, self._answering, self._speaking]:
                if task is not None and not task.done():
                    task.cancel()
                    with contextlib.suppress(BaseException):
                        await task
            if self._stream is not None:
                with contextlib.suppress(Exception):
                    await self._stream.close()
            if active.get(session_id) == self.connection_id:
                del active[session_id]
        await self._client.message("closed", reason=self._end)
        return self._end

    def stop(self, reason: EndReason = "visitor") -> None:
        if not self._stopped.is_set():
            self._end = reason
        self._stopped.set()

    async def audio(self, pcm: bytes) -> None:
        """Visitor audio: always to the STT (it must hear a takeover from its start); while
        the agent is audible, also measured for a takeover."""
        if self._stream is None:
            return
        budget = self._budget.spend(len(pcm), 2 * self._stream.rate)
        if budget != "ok":  # late audio from a stalled network is dropped; a flood closes
            if budget == "flood" and not self._stopped.is_set():
                logger.warning("cascade audio flood: closing", connection=self.connection_id)
                self.stop("audio_flood")
            return
        seconds = len(pcm) / (2 * self._stream.rate)
        if self._audible():
            spans = self._audible_spans
            if spans and spans[-1][1] >= self._sent_s - 0.001:
                spans[-1][1] = self._sent_s + seconds
            else:
                spans.append([self._sent_s, self._sent_s + seconds])
                del spans[:-20]
            was_hearing = self._gate.hearing
            if self._awaiting_words is not None:
                if time.monotonic() - self._awaiting_words > WORDS_WAIT_S:
                    self._take_over()  # long speech the STT has no words for yet
            elif self._gate.push(pcm):
                if self._setup.barge_in_words:
                    self._await_words()
                else:
                    self._take_over()
            elif self._setup.pause_on_speech and self._gate.hearing != was_hearing:
                if self._gate.hearing:
                    self._pause()
                else:
                    self._resume()
        self._sent_s += seconds
        with contextlib.suppress(ModelError):
            await self._stream.send_audio(pcm)

    def played_out(self) -> None:
        """The browser's playback drained: the cascade's gate keeps its own estimate."""

    async def page_changed(self, page: PageState) -> None:
        """The visitor's page moved: each cascade turn reads the session's page."""
        if self._start is not None:
            await self._service.voice_page(self._start, page)

    async def typed(self, text: str) -> None:
        """Words the visitor typed while voice is on: a turn like a spoken one, without
        speech-to-text; a reply being spoken is cut as speech over it would cut it."""
        text = text.strip()[:MAX_TYPED_CHARS]
        if not text:
            return
        if not self._typed.allow():
            await self._client.message("error", code="rate_limited", retryable=True)
            return
        if self._audible():
            self._take_over()
        self._pending.append((text[:MAX_MESSAGE_CHARS], time.monotonic(), None))
        if self._answering is None or self._answering.done():
            self._answering = asyncio.create_task(self._answer())

    async def mic_paused(self) -> None:
        if self._stream is not None:
            with contextlib.suppress(ModelError):
                await self._stream.end()

    def _audible(self) -> bool:
        if self._paused_at is not None:  # the rest waits in the browser until decided
            return True
        return time.monotonic() < self._playing_until + PLAYBACK_TAIL_S

    def _captioned(self) -> bool:
        """Whether words heard now are shown as the visitor's live caption. Not while the
        agent is audible before a takeover: that speech may be its own echo or a backchannel,
        and the visitor must never see the agent's words captioned as theirs."""
        return self._took_over or not self._audible()

    def _talked_over(self, utterance: Final) -> bool:
        """Whether the utterance began while the agent was audible."""
        if utterance.start_s is None:
            return self._audible()
        return any(a <= utterance.start_s < b for a, b in self._audible_spans)

    def _pause(self) -> None:
        """Speech started over the agent: silent in the browser until it is decided."""
        self._paused_at = time.monotonic()
        self._note("hold")

    def _resume(self) -> None:
        """Not a takeover: the agent goes on from where it was paused."""
        self._unpause()
        self._note("release")

    def _unpause(self) -> None:
        if self._paused_at is not None:
            paused = time.monotonic() - self._paused_at
            self._playing_until += paused  # it did not play meanwhile
            self._paused_s += paused
            self._paused_at = None

    def _await_words(self) -> None:
        """Speech over the agent is long enough to take over: silent until its words come."""
        self._awaiting_words = time.monotonic()
        self._words_from_s = self._sent_s - self._setup.barge_in_ms / 1000
        if self._paused_at is None:
            self._pause()

    def _words_heard(self, text: str, final: bool) -> None:
        """A transcript of speech awaiting its words. Judged on the whole utterance: any word
        that is not a backchannel takes over at once; a finished utterance that is only a
        backchannel lets the agent go on. A partial backchannel decides nothing yet."""
        if self._awaiting_words is None:
            return
        decision = word_decision(text, final, self._answers_question(self._words_from_s))
        if decision == "take_over":
            self._take_over()
        elif decision == "go_on":
            self._backchannel_pauses.append(time.monotonic() - self._awaiting_words)
            self._awaiting_words = None
            self._gate.reset()
            self.stats["backchannels"] += 1
            self._resume()

    def _answers_question(self, start_s: float | None) -> bool:
        """Whether an utterance over the agent is the answer to its question: the reply asked
        something and the utterance began in its last ANSWER_TAIL_S. Then "نعم" or "yes" is a
        turn, not a backchannel. Without the utterance's start, its arrival stands in."""
        if not self._asking or self._reply_end_s is None:
            return False
        began = self._sent_s if start_s is None else start_s
        return began >= self._reply_end_s - ANSWER_TAIL_S

    def _take_over(self) -> None:
        self._awaiting_words = None
        self._unpause()
        self._took_over = True
        self._took_over_at = time.monotonic()
        self._playing_until = 0.0
        self._gate.reset()
        self.stats["interruptions"] += 1
        if self._speaking is not None:
            self._speaking.cancel()
        self._note("interrupted")

    def _note(self, kind: str) -> None:
        """A browser message from synchronous code, kept until sent."""
        self._notes.add(note := asyncio.ensure_future(self._client.message(kind)))
        note.add_done_callback(self._notes.discard)

    async def _read(self, stream: SttStream) -> None:
        async for event in stream.events():
            self._words_heard(event.text, isinstance(event, Final))
            if isinstance(event, Partial) and event.text.strip() and self._captioned():
                # Live captions: the words so far (the browser replaces, never appends).
                await self._client.message("partial", text=event.text[:MAX_MESSAGE_CHARS])
            if not isinstance(event, Final) or not event.text.strip():
                continue
            if (
                self._talked_over(event)
                and not self._took_over
                and not self._answers_question(event.start_s)
            ):
                # Said over the agent and too short to take over: not a turn.
                self.stats["dropped_utterances"] += 1
                continue
            self._took_over = False
            self._timed = event.start_s is not None
            now = time.monotonic()
            ended = None if event.end_s is None else now - max(0.0, self._sent_s - event.end_s)
            self._pending.append((event.text.strip(), now, ended))
            if self._answering is None or self._answering.done():
                self._answering = asyncio.create_task(self._answer())

    async def _answer(self) -> None:
        while self._pending:
            words = " ".join(text for text, _, _ in self._pending)[:MAX_MESSAGE_CHARS]
            _, heard_at, ended_at = self._pending[-1]
            self._pending.clear()
            await self._turn(words, heard_at, ended_at)

    async def _turn(self, words: str, heard_at: float, ended_at: float | None = None) -> None:
        await self._client.message("heard", text=words)
        request = self._request.model_copy(
            update={
                "session_id": self.session_id,
                "message": words,
                "page": None,
                "shop_cart": self.shop_cart,
            }
        )
        timing: dict[str, float | None] = {
            "speech_end": ended_at,
            "heard": heard_at,
            "took_over": self._took_over_at,
        }
        self._took_over_at = None
        reply = Sentences(timing)
        # The reply is spoken sentence by sentence while the turn is still writing it.
        handling = asyncio.create_task(
            self._service.handle(request, spoken_by=self.connection_id, emit=reply.feed)
        )
        handling.add_done_callback(lambda _: reply.close())
        self._gate.reset()
        speaking = self._speaking = asyncio.create_task(self._speak(reply, timing))
        # A speech failure (a rate limit) is handled by how the turn ends: below when the
        # reply is stored, or not at all when the turn fails or the visitor leaves. It is
        # marked read here so that no path leaves it for the event loop to report.
        speaking.add_done_callback(_read_error)
        failure: BaseException | None = None
        try:
            await asyncio.wait({handling, speaking}, return_when=asyncio.FIRST_COMPLETED)
            if speaking.cancelled() and not handling.done():
                # Taken over while the reply was still being written: the visitor has moved
                # on, so the rest is not written. Their words and what they heard are kept
                # (the turn stores nothing until the model is done; its tools only read or
                # propose).
                handling.cancel()
                await asyncio.gather(handling, return_exceptions=True)
                await self._store_reply(reply.text, timing, interrupted=True, words=words)
                self.stats["turns"] += 1
                await self._client.message("turn_done", turn_id=reply.turn_id, interrupted=True)
                self._record_turn(reply.turn_id or "", words, reply.text, timing, True, True)
                return
            result = await handling
        except (ModelError, SessionBusy) as error:
            speaking.cancel()  # nothing of a failed turn is stored, so nothing more is said
            await asyncio.wait({speaking})
            kind = error.kind if isinstance(error, ModelError) else "busy"
            logger.warning("cascade turn failed", error_kind=kind)
            await self._client.message("turn_done", turn_id=None, interrupted=False, failed=kind)
            return
        finally:
            if not handling.done():  # the connection closed mid-turn
                handling.cancel()
                speaking.cancel()
        timing["reply"] = time.monotonic()
        matches = reply.text.strip() == result.reply.strip()
        if not matches:  # spoken from the stream, stored from the result: never expected
            logger.warning("cascade stream differs from reply")
        if result.ui:
            commands = [c.model_dump(mode="json") for c in result.ui]
            await self._client.message("ui", turn_id=result.turn_id, seq=0, commands=commands)
        await self._client.message("said", text=result.reply, turn_id=result.turn_id)
        try:
            await asyncio.wait({speaking})  # a takeover cancels it, not this turn
        finally:
            # Whatever ends the speech (its end, a takeover, a speech failure, the connection
            # closing), the reply is stored as far as it was heard.
            if not speaking.done():
                speaking.cancel()
                await asyncio.wait({speaking})
            failure = None if speaking.cancelled() else speaking.exception()
            interrupted = speaking.cancelled() or failure is not None
            await self._store_reply(result.reply, timing, interrupted)
        if failure is not None:
            logger.warning("cascade speech failed", error_kind=getattr(failure, "kind", "error"))
        self.stats["turns"] += 1
        await self._client.message("turn_done", turn_id=result.turn_id, interrupted=interrupted)
        self._record_turn(result.turn_id, words, result.reply, timing, interrupted, matches)

    async def _speak(self, reply: Sentences, timing: dict[str, float | None]) -> None:
        bytes_per_s = 2 * self._tts.rate
        first = True
        played_from = time.monotonic()
        sent = 0
        self._paused_s = 0.0
        self._reply_end_s = None
        try:
            async for sentence in reply:
                self._asking = asks(sentence)  # the last one decides
                async for pcm in self._tts.speak(self._speak_as(sentence), self._setup.voice):
                    now = time.monotonic()
                    if first:
                        first = False
                        timing["first_audio"] = played_from = now
                        await self._client.message("state", state="speaking", turn_id=reply.turn_id)
                    sent += len(pcm)
                    self._playing_until = max(now, self._playing_until) + len(pcm) / bytes_per_s
                    await self._client.audio(pcm)
            # All of it is on its way: where it ends, on the microphone stream's clock.
            self._reply_end_s = self._sent_s + max(0.0, self._playing_until - time.monotonic())
        finally:
            heard_s = min(time.monotonic() - played_from - self._paused_s, sent / bytes_per_s)
            timing["heard_s"] = heard_s if sent else 0.0
            timing["audio_s"] = sent / bytes_per_s

    async def _store_reply(
        self,
        reply: str,
        timing: dict[str, float | None],
        interrupted: bool,
        words: str | None = None,
    ) -> None:
        """Store the reply as far as it was heard; with `words`, the visitor's message too
        (a turn cut before the service stored it)."""
        said = reply
        if interrupted:
            # The share of the reply's audio that played. While the speech engine was still
            # sending, the whole length is not known: estimate it from the text.
            audio_s = max(timing.get("audio_s") or 0.0, len(reply) / SPOKEN_CHARS_PER_S)
            said = heard_part(reply, (timing.get("heard_s") or 0.0) / audio_s)
            said = f"{said} …" if said else ""
        now = datetime.now(UTC)
        messages = []
        if words:
            messages.append(SessionMessage(role="user", content=words, channel="voice", at=now))
        if said:
            messages.append(SessionMessage(role="assistant", content=said, channel="voice", at=now))
        if not messages or self._key is None:
            return
        try:
            await self._service.voice_append(self._key, messages)
        except Exception as error:  # the next turns are still served and stored
            logger.warning("cascade reply not stored", error=type(error).__name__)

    def _record_turn(
        self,
        turn_id: str,
        words: str,
        reply: str,
        timing: dict[str, float | None],
        interrupted: bool,
        stream_matches: bool,
    ) -> None:
        def ms(a: str, b: str) -> float | None:
            start, end = timing.get(a), timing.get(b)
            return None if start is None or end is None else round((end - start) * 1000, 1)

        self._record(
            CascadeTurnRecord(
                at=datetime.now(UTC),
                turn_id=turn_id,
                connection_id=self.connection_id,
                session_id=self.session_id or "",
                site_id=self._request.site_id,
                stt_model=self._stt.model,
                stt_language=self._setup.stt.language,
                keyterms=len(self._setup.stt.keyterms),
                keyterms_version=keyterms_version(self._setup.stt.keyterms),
                stt_start_times=self._timed,
                tts_model=self._tts.model,
                tts_voice=self._setup.voice.voice,
                heard_chars=len(words),
                said_chars=len(reply),
                speech_end_to_heard_ms=ms("speech_end", "heard"),
                heard_to_reply_ms=ms("heard", "reply"),
                heard_to_first_text_ms=ms("heard", "first_text"),
                heard_to_first_sentence_ms=ms("heard", "first_sentence"),
                stream_matches_reply=stream_matches,
                reply_to_first_audio_ms=ms("reply", "first_audio"),
                heard_to_first_audio_ms=ms("heard", "first_audio"),
                takeover_to_first_audio_ms=ms("took_over", "first_audio"),
                audio_out_ms=round((timing.get("audio_s") or 0.0) * 1000, 1),
                heard_ms=round((timing.get("heard_s") or 0.0) * 1000, 1),
                interrupted=interrupted,
                barge_in_words=self._setup.barge_in_words,
                backchannels_version=BACKCHANNELS_VERSION if self._setup.barge_in_words else None,
                backchannel_pause_ms=[round(s * 1000, 1) for s in self._backchannel_pauses],
            )
        )
        self._backchannel_pauses.clear()


def _read_error(task: asyncio.Task[None]) -> None:
    if not task.cancelled():
        task.exception()


class Sentences:
    """A turn's reply as it is written, released sentence by sentence for speech (the first
    chunk may end at a clause: spoken.first_chunk).

    Fed the turn's events. A sentence is released only while no tool is running: what the
    model writes after a tool call comes after its verified result, and a sentence it began
    before the call waits for the result too. What it wrote before any call (its "one
    moment") is spoken as the text channel shows it."""

    def __init__(self, timing: dict[str, float | None]) -> None:
        self.turn_id: str | None = None
        self.text = ""  # everything streamed so far
        self._timing = timing
        self._rest = ""
        self._tools = 0
        self._first = True  # nothing released yet
        self._ready: asyncio.Queue[str | None] = asyncio.Queue()

    def feed(self, event: TurnEvent) -> None:
        if isinstance(event, TurnStarted):
            self.turn_id = event.turn_id
        elif isinstance(event, ToolStarted):
            self._tools += 1
        elif isinstance(event, ToolFinished):
            self._tools -= 1
            self._release()
        elif isinstance(event, TextDelta):
            self._timing.setdefault("first_text", time.monotonic())
            self.text += event.text
            self._rest += event.text
            self._release()

    def close(self) -> None:
        """The turn ended (or failed): what is left is the last sentence."""
        self._tools = 0
        self._release()
        if self._rest.strip():
            self._put(self._rest.strip())
        self._rest = ""
        self._ready.put_nowait(None)

    def _release(self) -> None:
        if self._tools:
            return
        if self._first:  # the first chunk may end at a clause, to be heard sooner
            chunk, self._rest = first_chunk(self._rest)
            if chunk is None:
                return
            self._first = False
            self._put(chunk)
        done, self._rest = complete_sentences(self._rest)
        for sentence in done:
            self._put(sentence)

    def _put(self, sentence: str) -> None:
        self._timing.setdefault("first_sentence", time.monotonic())
        self._ready.put_nowait(sentence)

    async def __aiter__(self) -> AsyncIterator[str]:
        while (sentence := await self._ready.get()) is not None:
            yield sentence
