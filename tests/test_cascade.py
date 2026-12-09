"""Cascade voice: STT -> the typed turn's own TurnService path -> TTS, over fake speech
providers. These tests prove what the application does (one business path, storage on the
voice channel, session ownership, turn-taking, failures), not the providers."""

import asyncio
import dataclasses
import gc
from typing import Any

import numpy as np
import pytest

from tests.fake_speech import FakeStt, FakeTts
from tests.test_voice import Browser
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cascade import CascadeSession, CascadeSetup
from vagent.application.ports import ModelError, ModelResponse, ToolCall
from vagent.application.speech import SttConfig, TtsVoice
from vagent.application.spoken import complete_sentences, first_chunk
from vagent.application.turn_service import SessionBusy
from vagent.bootstrap import build_turn_service, load_sites
from vagent.config import Settings
from vagent.domain.sessions import Scope
from vagent.domain.turns import ModelInfo, ModelTiming, TurnRequest, Usage

pytestmark = pytest.mark.anyio

SITES = load_sites()
SITE = "demo-electronics"
SETUP = CascadeSetup(
    stt=SttConfig(language="ar-EG", keyterms=("Sony",)),
    voice=TtsVoice(voice="test", language="ar-EG"),
    barge_in_ms=300,
)


def speech(ms: int) -> bytes:
    t = np.arange(16 * ms) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 8000).astype("<i2").tobytes()


class World:
    def __init__(
        self,
        tts: FakeTts | None = None,
        stt: FakeStt | None = None,
        setup: CascadeSetup = SETUP,
        model: Any = None,
    ) -> None:
        self.setup = setup
        self.store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
        self.records: list[Any] = []
        self.model = model or FakeTextModel()
        self.service = build_turn_service(
            Settings(_env_file=None, model={"tools": True}),
            self.model,
            sessions=self.store,
            record=self.records.append,
            sites=SITES,
        )
        self.stt = stt or FakeStt()
        self.tts = tts or FakeTts()
        self.browser = Browser()

    async def start(self) -> Any:
        self.session = CascadeSession(
            stt=self.stt,
            tts=self.tts,
            service=self.service,
            request=TurnRequest(site_id=SITE, message="voice"),
            setup=self.setup,
            client=self.browser,
            record=self.records.append,
            speak_as=lambda text: text.upper(),
        )
        self.task = asyncio.create_task(self.session.run())
        stream = await self.stt.stream()
        await self.browser.wait("ready")
        return stream

    async def stop(self) -> str:
        self.session.stop()
        return await asyncio.wait_for(self.task, 5)

    async def stored(self) -> list[tuple[str, str, str]]:
        scope = Scope(tenant_id=SITES[SITE].tenant_id, site_id=SITE)
        session = await self.store.get(scope, self.session.session_id or "")
        assert session is not None
        return [(m.role, m.channel, m.content) for m in session.messages]


async def test_an_utterance_is_answered_by_the_typed_turn_path_and_spoken() -> None:
    w = World()
    stream = await w.start()
    stream.say("بكام بكسل 8 برو؟")
    done = await w.browser.wait("turn_done")
    await w.stop()

    assert not done["interrupted"]
    # The fake text model echoes the message: the reply came from TurnService.handle.
    assert await w.stored() == [
        ("user", "voice", "بكام بكسل 8 برو؟"),
        ("assistant", "voice", "[fake] بكام بكسل 8 برو؟"),
    ]
    system = w.model.calls[0][0]
    assert "read aloud" in system and "in digits" in system  # the cascade's voice rules
    assert "aloud, with the currency" not in system  # not native voice's "say numbers"
    assert w.tts.spoken == ["[FAKE] بكام بكسل 8 برو؟"]  # the spoken form went to the TTS
    assert len(w.browser.sound) == 2
    assert w.browser.of("said")[0]["text"] == "[fake] بكام بكسل 8 برو؟"
    [turn] = [r for r in w.records if r.kind == "turn"]
    [spoken] = [r for r in w.records if r.kind == "cascade_turn"]
    assert spoken.turn_id == turn.turn_id and spoken.stt_language == "ar-EG"
    assert spoken.keyterms == 1 and spoken.heard_to_first_audio_ms is not None


async def test_words_typed_while_cascade_voice_is_on_skip_speech_to_text() -> None:
    w = World()
    await w.start()
    assert w.browser.of("ready")[-1]["typed"] is True
    await w.session.typed("عندكم شواحن؟")
    await w.browser.wait("turn_done")
    await w.stop()
    assert w.browser.of("heard")[-1]["text"] == "عندكم شواحن؟"
    assert await w.stored() == [
        ("user", "voice", "عندكم شواحن؟"),
        ("assistant", "voice", "[fake] عندكم شواحن؟"),
    ]


async def test_typed_turns_wait_while_cascade_voice_owns_the_session() -> None:
    w = World()
    await w.start()
    typed = TurnRequest(site_id=SITE, session_id=w.session.session_id, message="hi")
    with pytest.raises(SessionBusy):
        await w.service.handle(typed)
    await w.stop()
    assert w.session.session_id not in w.service.voice_active
    assert (await w.service.handle(typed)).reply == "[fake] hi"


async def test_an_utterance_over_the_agent_without_a_takeover_is_not_a_turn() -> None:
    w = World(tts=FakeTts(chunks=10, gap_s=0.05))
    stream = await w.start()
    stream.say("first question")
    await w.browser.wait("state")
    await w.session.audio(speech(100))  # "mm": too short to take over
    await w.session.audio(b"\0\0" * 16 * 300)
    stream.say("mm")
    await w.browser.wait("turn_done")
    await w.stop()
    assert [m[2] for m in await w.stored() if m[0] == "user"] == ["first question"]
    assert w.session.stats["dropped_utterances"] == 1
    # The agent paused while it was undecided, then went on (as native app-owned barge-in).
    holds = [m["type"] for m in w.browser.messages if m["type"] in ("hold", "release")]
    assert holds == ["hold", "release"] and not w.browser.of("interrupted")


async def test_partial_words_are_live_captions_but_never_while_the_agent_is_heard() -> None:
    w = World(tts=FakeTts(chunks=20, gap_s=0.05))
    stream = await w.start()
    stream.hear("بكام")
    stream.hear("بكام البكسل")
    assert (await w.browser.wait("partial", 2))["text"] == "بكام البكسل"
    stream.say("بكام البكسل؟")
    await w.browser.wait("state")
    await asyncio.sleep(0.2)  # the reply is playing: what the STT hears may be its echo
    stream.hear("echo of the reply")
    await w.browser.wait("turn_done")
    await w.stop()
    assert [m["text"] for m in w.browser.of("partial")] == ["بكام", "بكام البكسل"]


async def test_a_takeover_stops_the_agent_and_its_words_start_the_next_turn() -> None:
    w = World(tts=FakeTts(chunks=40, gap_s=0.05))
    stream = await w.start()
    stream.say("tell me about the Sony and the Bose please")
    await w.browser.wait("state")
    await asyncio.sleep(0.8)  # part of the reply has played
    await w.session.audio(speech(400))
    await w.browser.wait("interrupted")
    first = await w.browser.wait("turn_done")
    assert first["interrupted"] and len(w.browser.sound) < 40
    stream.say("the cheaper one")
    await w.browser.wait("turn_done", 2)
    await w.stop()
    assert [m[2] for m in await w.stored() if m[0] == "user"] == [
        "tell me about the Sony and the Bose please",
        "the cheaper one",
    ]
    cut = next(r for r in w.records if r.kind == "cascade_turn")
    assert cut.interrupted and cut.heard_ms < cut.audio_out_ms + 1
    # The cut reply is stored as far as it was heard, like a native one.
    heard = next(m[2] for m in await w.stored() if m[0] == "assistant")
    assert heard.endswith(" …") and heard.startswith("[fake] tell")
    assert len(heard) < len("[fake] tell me about the Sony and the Bose please")


async def test_an_stt_provider_that_refuses_ends_voice_with_a_clear_reason() -> None:
    w = World(stt=FakeStt(refuse=ModelError("rejected", "bad key")))
    session = CascadeSession(
        stt=w.stt,
        tts=w.tts,
        service=w.service,
        request=TurnRequest(site_id=SITE, message="voice"),
        setup=SETUP,
        client=w.browser,
        record=w.records.append,
    )
    assert await session.run() == "provider_error"
    assert w.browser.of("closed") == [{"type": "closed", "reason": "provider_error"}]
    assert session.session_id not in w.service.voice_active


async def test_an_utterance_that_began_over_the_agent_is_judged_by_its_start() -> None:
    """Echo of the reply's last words: its final arrives after the agent stopped."""
    w = World(tts=FakeTts(chunks=3, gap_s=0.05))
    stream = await w.start()
    await w.session.audio(speech(20))  # the stream has begun
    stream.say("first question")
    await w.browser.wait("state")
    began = stream.sent_s
    await w.session.audio(speech(100))  # echo, too short to take over
    await w.browser.wait("turn_done")
    await asyncio.sleep(0.5)  # the agent has stopped; then the finals arrive
    stream.say("وأحسن سعر", start_s=began)
    await w.session.audio(speech(20))
    stream.say("and the Bose?", start_s=stream.sent_s)
    await w.browser.wait("turn_done", 2)
    await w.stop()
    assert [m[2] for m in await w.stored() if m[0] == "user"] == ["first question", "and the Bose?"]


@pytest.mark.parametrize("end", ["speech engine fails", "connection closes"])
async def test_a_reply_that_never_finished_playing_is_stored_as_far_as_heard(end: str) -> None:
    reply = "[fake] tell me about the Sony and the Bose please"
    tts = FakeTts(chunks=40, gap_s=0.05, fail_after=12 if end == "speech engine fails" else None)
    w = World(tts=tts)
    stream = await w.start()
    stream.say("tell me about the Sony and the Bose please")
    await w.browser.wait("state")
    await asyncio.sleep(0.9)
    if end == "speech engine fails":
        await w.browser.wait("turn_done")
    await w.stop()
    stored = await w.stored()
    assert stored[0][0] == "user" and len(stored) == 2
    assert stored[1][2].endswith(" …") and len(stored[1][2]) < len(reply)


async def test_audio_faster_than_speech_closes_the_cascade_too() -> None:
    w = World()
    stream = await w.start()
    second = b"\x00\x00" * 16000
    for _ in range(4):  # a burst a stalled network could release: accepted
        await w.session.audio(second)
    assert not w.task.done()
    for _ in range(3):  # a longer stall released at once: dropped, the conversation goes on
        await w.session.audio(second)
    assert not w.task.done()
    for _ in range(30):  # far more than anyone can say
        await w.session.audio(second)
    assert await asyncio.wait_for(w.task, 5) == "audio_flood"
    assert stream.sent_s < 7


WORDS = dataclasses.replace(SETUP, barge_in_words=True)


async def test_with_word_evidence_a_backchannel_lets_the_agent_go_on() -> None:
    w = World(tts=FakeTts(chunks=30, gap_s=0.05), setup=WORDS)
    stream = await w.start()
    stream.say("first question")
    await w.browser.wait("state")
    await asyncio.sleep(0.3)
    await w.session.audio(speech(400))  # long enough to take over: paused, words decide
    await w.browser.wait("hold")
    stream.hear("تمام")  # a partial backchannel decides nothing yet
    await asyncio.sleep(0.1)
    assert not w.browser.of("release") and not w.browser.of("interrupted")
    stream.say("تمام")  # the whole utterance was only that
    await w.browser.wait("release")
    first = await w.browser.wait("turn_done")
    await w.stop()
    assert not first["interrupted"] and not w.browser.of("interrupted")
    assert [m[2] for m in await w.stored() if m[0] == "user"] == ["first question"]
    [turn] = [r for r in w.records if r.kind == "cascade_turn"]
    assert turn.barge_in_words and turn.backchannels_version
    assert len(turn.backchannel_pause_ms) == 1 and turn.backchannel_pause_ms[0] >= 100


@pytest.mark.parametrize("words", ["تمام، أضفها", "لا استنى"])
async def test_with_word_evidence_any_other_word_takes_over(words: str) -> None:
    w = World(tts=FakeTts(chunks=40, gap_s=0.05), setup=WORDS)
    stream = await w.start()
    stream.say("first question")
    await w.browser.wait("state")
    await asyncio.sleep(0.3)
    await w.session.audio(speech(400))
    await w.browser.wait("hold")
    stream.hear(words)  # the first word may be a backchannel; the utterance is not
    await w.browser.wait("interrupted")
    stream.say(words)
    await w.browser.wait("turn_done")
    await w.browser.wait("turn_done", 2)
    await w.stop()
    assert [m[2] for m in await w.stored() if m[0] == "user"] == ["first question", words]


async def test_with_word_evidence_long_speech_without_words_still_takes_over() -> None:
    w = World(tts=FakeTts(chunks=60, gap_s=0.05), setup=WORDS)
    stream = await w.start()
    stream.say("first question")
    await w.browser.wait("state")
    await asyncio.sleep(0.3)
    for _ in range(16):  # 1.6 s of speech, and the STT says nothing
        await w.session.audio(speech(100))
        await asyncio.sleep(0.1)
    await w.browser.wait("interrupted")
    await w.stop()


@pytest.mark.parametrize("setup", [SETUP, WORDS], ids=["level", "words"])
async def test_a_short_answer_over_the_end_of_a_question_is_a_turn(setup: CascadeSetup) -> None:
    """W1: "نعم" said over the last words of "…the black one?" answers it."""
    w = World(tts=FakeTts(chunks=8, gap_s=0.0, chunk_s=0.1), setup=setup)
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("do you have it in black?")  # the fake model's reply repeats it: a question
    await w.browser.wait("state")
    await asyncio.sleep(0.6)  # 0.8 s of reply sent at once; its last second is playing
    began = stream.sent_s
    await w.session.audio(speech(400))  # long enough to take over (word mode: words decide)
    stream.say("نعم", start_s=began)
    first = await w.browser.wait("turn_done")
    await w.browser.wait("turn_done", 2)
    await w.stop()
    users = [m[2] for m in await w.stored() if m[0] == "user"]
    assert users == ["do you have it in black?", "نعم"]
    assert first["turn_id"]


async def test_the_same_word_early_in_a_question_stays_a_backchannel() -> None:
    w = World(tts=FakeTts(chunks=40, gap_s=0.05), setup=WORDS)
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("which of these do you want?")
    await w.browser.wait("state")
    await asyncio.sleep(0.3)  # most of the reply is still to come
    began = stream.sent_s
    await w.session.audio(speech(400))
    await w.browser.wait("hold")
    stream.say("نعم", start_s=began)
    await w.browser.wait("release")
    await w.browser.wait("turn_done")
    await w.stop()
    assert [m[2] for m in await w.stored() if m[0] == "user"] == ["which of these do you want?"]


class Writer:
    """A model that writes its reply in steps: text, a pause (seconds) or a tool call."""

    info = ModelInfo(route="fake", protocol="fake", model_id="writer")

    def __init__(self, *steps: str | float | ToolCall) -> None:
        self.steps = steps
        self.log: list[str] = []  # what happened, in order
        self.calls = 0

    async def generate(
        self, system: str, messages: Any, *, tools: Any = None, on_text: Any = None
    ) -> ModelResponse:
        text = ""
        self.calls += 1
        for step in self.steps if self.calls == 1 else ("Sure.",):  # later turns: short
            if isinstance(step, float):
                await asyncio.sleep(step)
            elif isinstance(step, ToolCall):
                await tools([step])
                self.log.append("tool done")
            else:
                text += step
                on_text(step)
        timing = ModelTiming(ttft_ms=1.0, generation_ms=1.0, total_ms=1.0)
        return ModelResponse(text, Usage(input_tokens=1, output_tokens=1), timing)


class Ears(FakeTts):
    def __init__(self, log: list[str]) -> None:
        super().__init__()
        self.log = log

    async def speak(self, text: str, voice: TtsVoice) -> Any:
        self.log.append(f"say {text}")
        async for pcm in super().speak(text, voice):
            yield pcm


def test_sentences_are_cut_at_their_ends_never_inside_a_number() -> None:
    assert complete_sentences("It costs 3.5 SAR. Want it? Yes") == (
        ["It costs 3.5 SAR.", "Want it?"],
        " Yes",
    )
    assert complete_sentences("عندنا سماعتين؟ الأولى") == (["عندنا سماعتين؟"], " الأولى")
    assert complete_sentences("No end yet") == ([], "No end yet")


async def test_the_reply_is_spoken_while_it_is_still_being_written() -> None:
    model = Writer("Sure, one moment. ", 0.8, "The second sentence comes later.")
    w = World(model=model)
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("hello")
    await w.browser.wait("turn_done")
    await w.stop()
    [turn] = [r for r in w.records if r.kind == "cascade_turn"]
    assert turn.heard_to_first_audio_ms < turn.heard_to_reply_ms - 500
    assert turn.heard_to_first_text_ms <= turn.heard_to_first_sentence_ms
    assert w.tts.spoken == ["SURE, ONE MOMENT.", "THE SECOND SENTENCE COMES LATER."]
    assert turn.stream_matches_reply
    # Stored whole, as the turn wrote it: the same text a typed turn would store.
    assert [m[2] for m in await w.stored() if m[0] == "assistant"] == [
        "Sure, one moment. The second sentence comes later."
    ]


async def test_a_sentence_begun_before_a_tool_waits_for_its_result() -> None:
    search = ToolCall("c1", "search_products", {"query": "Sony"})
    model = Writer("Let me check. The cheapest", 0.2, search, " is 99 SAR.")
    w = World(model=model, tts=Ears(model.log))
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("cheapest Sony?")
    await w.browser.wait("turn_done")
    await w.stop()
    assert model.log == ["say LET ME CHECK.", "tool done", "say THE CHEAPEST IS 99 SAR."]


async def test_a_turn_that_fails_mid_reply_stores_nothing_and_says_no_more() -> None:
    class Failing(Writer):
        async def generate(self, *args: Any, **kwargs: Any) -> Any:
            kwargs["on_text"]("Half of it. ")
            await asyncio.sleep(0.3)
            raise ModelError("unavailable", "dropped")

    w = World(model=Failing())
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("hello")
    done = await w.browser.wait("turn_done")
    await w.stop()
    assert done["failed"] == "unavailable"
    assert [m for m in await w.stored() if m[0] == "assistant"] == []


async def test_speech_that_fails_while_the_turn_is_written_leaves_no_error_unread() -> None:
    """The speech engine gives up (a rate limit) while the model is still writing, then the
    visitor leaves: the speech failure is read, not left for the event loop to report."""

    class Slow(Writer):
        async def generate(self, *args: Any, **kwargs: Any) -> Any:
            kwargs["on_text"]("This first sentence is long enough to be spoken. ")
            await asyncio.sleep(5)
            raise AssertionError("never reached: the visitor leaves first")

    unread: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: unread.append(context))
    w = World(model=Slow(), tts=FakeTts(fail_after=0))
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("hello")
    await w.browser.wait("heard")
    await asyncio.sleep(0.3)  # the first sentence was spoken, and its speech failed
    await w.stop()
    del w, stream  # an unread task exception is reported when the task is collected
    gc.collect()
    assert unread == []


async def test_a_takeover_while_the_reply_is_written_answers_at_once() -> None:
    """The visitor moved on: the old reply is not finished first."""
    model = Writer("Here is the first part of a long answer. ", 4.0, "This is never written.")
    w = World(model=model, tts=FakeTts(chunks=40, gap_s=0.05))
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("tell me everything")
    await w.browser.wait("state")
    await asyncio.sleep(0.5)
    await w.session.audio(speech(400))
    await w.browser.wait("interrupted")
    first = await w.browser.wait("turn_done", within=1)
    assert first["interrupted"]
    stream.say("just the price")
    await w.browser.wait("turn_done", 2, within=3.5)  # the old turn alone needed 4 s more
    await w.stop()
    assert [m[1:] for m in await w.stored()] == [
        ("voice", "tell me everything"),
        ("voice", next(m[2] for m in await w.stored() if m[0] == "assistant")),
        ("voice", "just the price"),
        ("voice", "Sure."),
    ]
    cut = next(m[2] for m in await w.stored() if m[0] == "assistant")
    assert cut.startswith("Here is") and cut.endswith(" …")
    cut_turn, next_turn = [r for r in w.records if r.kind == "cascade_turn"]
    assert cut_turn.interrupted and next_turn.takeover_to_first_audio_ms < 2000


async def test_each_turn_records_the_time_from_the_end_of_speech_to_its_transcript() -> None:
    w = World()
    stream = await w.start()
    await w.session.audio(speech(1000))  # 1 s of audio sent; the speech ended at 0.6 s
    stream.say("hello", start_s=0.1, end_s=0.6)
    await w.browser.wait("turn_done")
    await w.stop()
    [turn] = [r for r in w.records if r.kind == "cascade_turn"]
    assert turn.speech_end_to_heard_ms == pytest.approx(400, abs=60)
    assert turn.heard_to_first_audio_ms is not None


def test_the_first_chunk_may_end_at_a_clause_once_it_is_a_phrase() -> None:
    assert first_chunk("عندنا سماعة سوني بسعر حلو جداً، وكمان في بوز") == (
        "عندنا سماعة سوني بسعر حلو جداً،",
        " وكمان في بوز",
    )
    assert first_chunk("Yes, we do") == (None, "Yes, we do")  # too short to stand alone
    assert first_chunk("The price is 1,299 SAR for the") == (None, "The price is 1,299 SAR for the")
    assert first_chunk("Sure. And then, more words here") == ("Sure.", " And then, more words here")


async def test_the_first_clause_is_spoken_before_its_sentence_ends() -> None:
    model = Writer("We have two Sony headphones in stock, ", 0.8, "the cheaper one is 299 SAR.")
    w = World(model=model)
    stream = await w.start()
    await w.session.audio(speech(20))
    stream.say("which Sony?")
    await w.browser.wait("turn_done")
    await w.stop()
    [turn] = [r for r in w.records if r.kind == "cascade_turn"]
    assert w.tts.spoken == ["WE HAVE TWO SONY HEADPHONES IN STOCK,", "THE CHEAPER ONE IS 299 SAR."]
    assert turn.heard_to_first_audio_ms < turn.heard_to_reply_ms - 500
