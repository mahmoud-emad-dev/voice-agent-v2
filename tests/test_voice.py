"""Native voice: the coordinator over a fake provider, the protocol parser, the setup.

The fake provider (tests/fake_voice.py) stands in for Gemini Live: these tests prove what the
application does with provider events (store, tools, page commands, interruptions,
reconnects, the cap), not the provider. Real-provider behaviour is measured by the P8 smoke
and evals/voice.
"""

import asyncio
import json
from typing import Any, cast

import numpy as np
import pytest

from tests.fake_voice import FakeConnection, FakeVoice
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.adapters.outbound.voice.gemini_live import (
    GeminiLiveConnection,
    GeminiLiveVoice,
    parse,
)
from vagent.application.interruption import BargeInGate, heard_part, is_backchannel
from vagent.application.ports import ModelError, ToolCall, ToolDeclaration, ToolReply
from vagent.application.realtime import (
    AudioOut,
    GenerationDone,
    GoAway,
    InputText,
    Interrupted,
    OutputText,
    Resumable,
    ToolCalls,
    ToolsCancelled,
    TurnDone,
    VoiceSetup,
    VoiceUsage,
)
from vagent.application.store_profile import Guide, StoreGuide
from vagent.application.turn_service import SessionBusy, TurnService
from vagent.application.voice import MARKUP_NOTE, VoiceClient, VoicePricing, VoiceSession
from vagent.bootstrap import build_turn_service, load_sites
from vagent.config import Settings
from vagent.domain.sessions import Scope
from vagent.domain.sites import VoiceFallback, VoiceProfile
from vagent.domain.turns import Message, TurnRequest, UIAck

pytestmark = pytest.mark.anyio

SITES = load_sites()
PROFILE = VoiceProfile()
PRICING = VoicePricing(text_in=0.75, audio_in=3.0, text_out=4.5, audio_out=12.0)


class Browser(VoiceClient):
    """What the browser received."""

    def __init__(self) -> None:
        self.sound: list[bytes] = []
        self.messages: list[dict[str, Any]] = []
        self._new = asyncio.Event()

    async def audio(self, pcm: bytes) -> None:
        self.sound.append(pcm)

    async def message(self, kind: str, **fields: Any) -> None:
        self.messages.append({"type": kind, **fields})
        self._new.set()

    async def wait(self, kind: str, count: int = 1, within: float = 5) -> dict[str, Any]:
        async with asyncio.timeout(within):
            while len(found := [m for m in self.messages if m["type"] == kind]) < count:
                self._new.clear()
                await self._new.wait()
        return found[count - 1]

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.messages if m["type"] == kind]


class World:
    def __init__(
        self,
        site: str = "demo-electronics",
        profile: VoiceProfile = PROFILE,
        service: TurnService | None = None,
        store: InMemorySessionStore | None = None,
        words: Any = None,
    ) -> None:
        self.words = words
        self.store = store or InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
        self.records: list[Any] = []
        self.service: TurnService = service or build_turn_service(
            Settings(_env_file=None, model={"tools": True}),
            FakeTextModel(),
            sessions=self.store,
            record=self.records.append,
            sites=SITES,
        )
        self.port = FakeVoice()
        self.browser = Browser()
        self.site = site
        self.profile = profile

    def voice(
        self, session_id: str | None = None, shop_cart: str | None = None, page: Any = None
    ) -> VoiceSession:
        return VoiceSession(
            port=self.port,
            service=self.service,
            request=TurnRequest(
                site_id=self.site,
                session_id=session_id,
                message="voice",
                shop_cart=shop_cart,
                page=page,
            ),
            profile=self.profile,
            client=self.browser,
            record=self.records.append,
            pricing=PRICING,
            words=self.words,
        )

    async def start(
        self, session_id: str | None = None, shop_cart: str | None = None, page: Any = None
    ) -> tuple[VoiceSession, FakeConnection]:
        self.session = self.voice(session_id, shop_cart, page)
        self.task = asyncio.create_task(self.session.run())
        conn = await self.port.connection()
        await self.browser.wait("ready")
        return self.session, conn

    async def stop(self) -> str:
        self.session.stop()
        return await asyncio.wait_for(self.task, 5)

    async def stored(self) -> list[tuple[str, str, str]]:
        scope = Scope(tenant_id=SITES[self.site].tenant_id, site_id=self.site)
        session = await self.store.get(scope, self.session.session_id or "")
        assert session is not None
        return [(m.role, m.channel, m.content) for m in session.messages]


def spoken(heard: list[str], said: list[str]) -> list[Any]:
    return [
        *(InputText(t) for t in heard),
        AudioOut(b"\x01\x00" * 240),
        *(OutputText(t) for t in said),
        GenerationDone(),
        TurnDone(),
        VoiceUsage(
            input_tokens=600, output_tokens=150, input_audio_tokens=50, output_audio_tokens=140
        ),
    ]


async def test_a_tool_call_written_as_text_is_not_shown_or_stored_and_the_model_is_told() -> None:
    w = World()
    _, conn = await w.start()
    # Gemini Live once wrote its call into the transcript; the tag is split across pieces.
    said = ["ثواني وبشوف المتوفر.<", "tool_call>search_products{category:audio}", "</tool_call>"]
    conn.emit(*spoken(["أبي سماعة للسفر"], said))
    await w.browser.wait("turn_done")
    assert await w.stop() == "visitor"

    assert [m["text"] for m in w.browser.of("said")] == ["ثواني وبشوف المتوفر."]
    assert await w.stored() == [
        ("user", "voice", "أبي سماعة للسفر"),
        ("assistant", "voice", "ثواني وبشوف المتوفر."),
    ]
    assert conn.notes == [MARKUP_NOTE]  # no tool was called: asked to call it, not write it


async def test_page_changes_that_did_not_happen_are_told_to_the_model_once() -> None:
    w = World()
    session, conn = await w.start()
    conn.emit(*spoken(["افتح تفاصيل السماعة"], ["فتحت لك التفاصيل."]))
    await w.browser.wait("turn_done")
    refused = UIAck(seq=0, type="open_quick_view", status="failed",
                    detail="another store dialog is open")  # fmt: skip
    moved = UIAck(seq=2, type="show_image", status="stale")  # a newer one replaced it
    done = UIAck(seq=1, type="show_products", status="done")
    frame = UIAck(seq=3, type="highlight_products", status="failed")  # visual help only
    await session.ui_failed([refused, done, moved, frame])
    await session.ui_failed([refused])  # the same command again: told once
    assert await w.stop() == "visitor"
    (note,) = conn.notes
    assert "not the visitor" in note and "open_quick_view (another store dialog is open)" in note
    assert "focus_spec" not in note
    assert "show_image" not in note and "highlight_products" not in note
    assert "never apologise" in note


async def test_context_echoed_into_a_reply_is_dropped_and_the_answer_kept() -> None:
    w = World()
    _, conn = await w.start()
    # After a rebuilt connection the model once read its page context back before answering.
    said = [
        "<context><page_",
        "context> view: home; visible KT-157</page_context></context>",
        "Yes, 5199 SAR.",
    ]
    conn.emit(*spoken(["iPad Pro 512?"], said))
    await w.browser.wait("turn_done")
    assert await w.stop() == "visitor"

    assert "".join(m["text"] for m in w.browser.of("said")) == "Yes, 5199 SAR."
    assert conn.notes == []  # no tool call was written: nothing to ask for


async def test_the_models_english_note_in_an_arabic_reply_is_not_shown_or_stored() -> None:
    w = World()
    _, conn = await w.start()
    # Seen once: planning between spoken Arabic words; the audio was Arabic only.
    said = [
        "تمام، براجع معك الطلب. في سلتك",
        "9 SAR with free delivery.\nMissing: details, payment.\nI need ",
        "to relay this summary and ask the user.",
        " AirPods Pro 3 بقيمة 999 ريال.",
    ]
    conn.emit(*spoken(["راجع طلبي"], said))
    await w.browser.wait("turn_done")
    assert await w.stop() == "visitor"

    shown = "".join(m["text"] for m in w.browser.of("said"))
    assert shown == "تمام، براجع معك الطلب. في سلتك AirPods Pro 3 بقيمة 999 ريال."
    assert (await w.stored())[-1] == ("assistant", "voice", shown)


async def test_a_spoken_turn_is_stored_once_as_its_final_transcripts() -> None:
    w = World()
    _, conn = await w.start()
    conn.emit(*spoken(["بكام ", "بكسل 8 برو؟"], ["بـ ", "3999 ريال."]))
    await w.browser.wait("turn_done")
    assert await w.stop() == "visitor"

    # Pieces went to the browser for display; the store has one pair, on channel voice.
    assert [m["text"] for m in w.browser.of("heard")] == ["بكام ", "بكسل 8 برو؟"]
    assert await w.stored() == [
        ("user", "voice", "بكام بكسل 8 برو؟"),
        ("assistant", "voice", "بـ 3999 ريال."),
    ]
    assert w.browser.sound == [b"\x01\x00" * 240]
    turn = next(r for r in w.records if r.kind == "voice_turn")
    assert turn.stored and not turn.interrupted and turn.heard_chars == len("بكام بكسل 8 برو؟")
    session = next(r for r in w.records if r.kind == "voice_session")
    assert (session.turns, session.stored, session.end) == (1, 1, "visitor")


async def test_the_voice_context_is_the_text_context_plus_the_voice_rules() -> None:
    w = World()
    # An earlier typed turn: the voice connection starts with it as history.
    typed = await w.service.handle(TurnRequest(site_id="demo-electronics", message="hello"))
    _, conn = await w.start(typed.session_id)
    setup = conn.setup
    assert "# Voice channel" in setup.system and "# Shop tools" in setup.system
    assert [m.role for m in setup.history] == ["user", "assistant", "user"]
    assert setup.history[0].content == "hello"
    assert "speaking" in setup.history[-1].content  # the voice input note, no message
    assert {t.name for t in setup.tools} >= {"search_products", "propose_add_to_cart"}
    await w.stop()


async def test_voice_tool_calls_run_through_the_shared_tool_runner_and_page_commands() -> None:
    w = World()
    _, conn = await w.start()
    call = ToolCall("c1", "search_products", {"brand": "samsung", "category": "smartwatches"})
    conn.emit(InputText("وريني ساعات سامسونج"), ToolCalls((call,)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    # Live sends verified cue candidates with the tool result, before hearing the answer.
    batch = await w.browser.wait("ui")
    assert [c["type"] for c in batch["commands"]] == ["show_products", "highlight_products"]
    conn.emit(*spoken([], ["عندنا ساعة سامسونج."]))
    await w.browser.wait("turn_done")
    await w.stop()

    # The same call through a typed turn's ToolRunner gives the model the same result.
    text_model = FakeTextModel(scripts=[[[call], "ok"]])
    text = build_turn_service(
        Settings(_env_file=None, model={"tools": True}), text_model, sites=SITES
    )
    await text.handle(TurnRequest(site_id="demo-electronics", message="وريني ساعات سامسونج"))
    assert conn.replies[0].content == text_model.tool_replies[0][0].content

    shown = [c for m in w.browser.of("ui") for c in m["commands"]]
    assert shown[0]["type"] == "show_products" and shown[0]["product_ids"] == ["NB-SW-001"]
    assert [(m["name"], m["status"]) for m in w.browser.of("tool")] == [
        ("search_products", "started"),
        ("search_products", "ok"),
    ]
    turn = next(r for r in w.records if r.kind == "voice_turn")
    assert [(c.name, c.status) for c in turn.tool_calls] == [("search_products", "ok")]
    # The record says what was found and shown, as a typed turn's does.
    assert [(e.kind, e.product_ids) for e in turn.events] == [("products_found", ["NB-SW-001"])]
    assert [(c.type, c.product_ids) for c in turn.ui_commands] == [
        ("show_products", ["NB-SW-001"]),
        ("highlight_products", ["NB-SW-001"]),
    ]
    # The wait is measured: silence from the call to the next audio, no words before it.
    assert turn.tool_silence_ms is not None and turn.spoke_before_tool is False


async def test_spoken_agreement_never_adds_to_the_cart() -> None:
    w = World()
    _, conn = await w.start()
    offer = ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-007"})
    conn.emit(InputText("تمام ضيفه للسلة"), ToolCalls((offer,)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    conn.emit(*spoken([], ["اضغط إضافة على البطاقة."]))
    await w.browser.wait("turn_done")
    await w.stop()

    assert conn.replies[0].content.get("status") == "awaiting_visitor_confirmation"
    cards = [c for m in w.browser.of("ui") for c in m["commands"]]
    assert [c["type"] for c in cards] == ["show_cart_proposal"]
    scope = Scope(tenant_id="demo", site_id="demo-electronics")
    session = await w.store.get(scope, w.session.session_id or "")
    assert session is not None and session.cart.count == 0  # offered, not added


@pytest.mark.parametrize("asked_first", [True, False])
async def test_an_offer_whose_question_was_already_spoken_is_not_asked_again(
    asked_first: bool,
) -> None:
    w = World()
    _, conn = await w.start()
    said = "تحب أضيفه لسلتك؟" if asked_first else "لحظة."
    offer = ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-007"})
    conn.emit(InputText("أبي هذا"), AudioOut(b"\0\0"), OutputText(said), ToolCalls((offer,)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    await w.stop()
    assert ("do not ask or say it again" in conn.replies[0].content["note"]) is asked_first


async def test_a_sentence_in_the_other_language_points_to_the_button_once() -> None:
    w = World()
    _, conn = await w.start()
    conn.emit(*spoken(["iPhone 17 Pro"], ["عندنا."]))
    conn.emit(*spoken(["Which one has the better battery?"], ["الأول."]))
    conn.emit(*spoken(["And which one is lighter?"], ["الثاني."]))
    await asyncio.wait_for(conn.context_added.wait(), 5)
    await w.stop()
    assert len([c for c in conn.context if "ع / EN" in c]) == 1


async def test_a_barge_in_tells_the_browser_and_stores_the_cut_reply_once() -> None:
    w = World()
    _, conn = await w.start()
    conn.emit(InputText("I need headphones"), AudioOut(b"\0\0"), OutputText("We have the Sony"))
    conn.emit(Interrupted(), InputText("cheaper please"), TurnDone())
    await w.browser.wait("interrupted")
    conn.emit(*spoken([], ["The cheapest is 700 SAR."]))
    await w.browser.wait("turn_done", 2)
    await w.stop()

    assert await w.stored() == [
        ("user", "voice", "I need headphones"),
        ("assistant", "voice", "We have the Sony …"),
        ("user", "voice", "cheaper please"),  # the words that interrupted start the next turn
        ("assistant", "voice", "The cheapest is 700 SAR."),
    ]
    assert [r.interrupted for r in w.records if r.kind == "voice_turn"] == [True, False]


async def test_a_cancelled_tool_result_is_not_sent_but_its_effect_stays() -> None:
    w = World()
    _, conn = await w.start()
    conn.emit(InputText("add the Pixel 8"), ToolsCancelled(("c1",)))
    conn.emit(ToolCalls((ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-007"}),)))
    await w.browser.wait("ui")  # the offer card is shown: the proposal exists
    conn.emit(TurnDone())
    await w.browser.wait("turn_done")
    await w.stop()
    assert conn.replies == []  # the provider no longer wanted it
    turn = next(r for r in w.records if r.kind == "voice_turn")
    assert turn.cancelled_calls == ["c1"] and turn.tool_calls[0].status == "ok"


async def test_a_dropped_provider_connection_resumes_with_its_handle() -> None:
    w = World()
    _, first = await w.start()
    first.emit(Resumable("handle-1"), *spoken(["hello"], ["Hi!"]))
    await w.browser.wait("turn_done")
    first.fail(ModelError("unavailable", "network"))
    second = await w.port.connection()
    await w.browser.wait("ready", 2)
    assert second.setup.resume == "handle-1"
    second.emit(*spoken(["and you?"], ["Fine."]))
    await w.browser.wait("turn_done", 2)
    await w.stop()
    assert [c for _, _, c in await w.stored()] == ["hello", "Hi!", "and you?", "Fine."]
    assert w.browser.of("state")[-1]["state"] != "reconnecting"
    session = next(r for r in w.records if r.kind == "voice_session")
    assert (session.provider_connections, session.resumed, session.rebuilt) == (2, 1, 0)


@pytest.mark.parametrize("filler", [False, True])
@pytest.mark.parametrize("answers", [True, False])
async def test_a_looked_up_models_listing_waits_for_the_sound_after_the_search(
    filler: bool, answers: bool
) -> None:
    w = World()
    _, conn = await w.start()
    conn.emit(InputText("كم سعر بكسل 8"))
    if filler:  # "one moment" before the search is not the answer
        conn.emit(AudioOut(b"\x01\x00" * 240), OutputText("لحظة."))
    conn.emit(ToolCalls((ToolCall("c1", "search_products", {"query": "Google Pixel 8"}),)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    assert w.browser.of("ui") == []

    # Without a sound after it, the end of the turn shows it.
    conn.emit(*(spoken([], ["سعره 2499."]) if answers else [GenerationDone(), TurnDone()]))
    await w.browser.wait("turn_done")
    await w.stop()
    shown = [c["type"] for m in w.browser.of("ui") for c in m["commands"]]
    assert shown == ["show_products", "highlight_products"]


async def test_a_listing_that_waited_is_dropped_when_the_visitor_talks_over_the_answer() -> None:
    w = World()
    _, conn = await w.start()
    conn.emit(InputText("كم سعر بكسل 8"), AudioOut(b"\x01\x00" * 240), OutputText("لحظة."))
    conn.emit(ToolCalls((ToolCall("c1", "search_products", {"query": "Google Pixel 8"}),)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    conn.emit(Interrupted(), InputText("لا خلاص"), TurnDone())
    await w.browser.wait("turn_done")
    await w.stop()
    assert w.browser.of("turn_done")[0]["interrupted"] is True
    assert w.browser.of("ui") == []


async def test_without_a_usable_handle_the_provider_session_is_rebuilt_from_the_store() -> None:
    w = World()
    _, first = await w.start()
    first.emit(Resumable("expired"), *spoken(["my name is Sara"], ["Nice to meet you, Sara."]))
    await w.browser.wait("turn_done")
    await asyncio.sleep(0.05)  # the turn is stored
    w.port.refuse(ModelError("rejected", "invalid handle"))
    first.fail(ModelError("unavailable", "network"))
    rebuilt = await w.port.connection()
    assert rebuilt.setup.resume is None
    # The canonical conversation, as stored, is the new provider session's history.
    assert [m.content for m in rebuilt.setup.history[:2]] == [
        "my name is Sara",
        "Nice to meet you, Sara.",
    ]
    await w.stop()


FALLBACK = PROFILE.model_copy(
    update={
        "model": "gemini-3.8-live",
        "thinking": None,
        "fallback": VoiceFallback(model="gemini-4-live", voice="Puck"),
    }
)


def test_thinking_none_in_a_site_file_means_no_thinking_setting() -> None:
    raw = {"model": "gemini-3.8-live", "thinking": "none"}
    profile = VoiceProfile.model_validate(raw | {"fallback": {"model": "m-4", "voice": "Puck"}})
    assert profile.thinking is None and profile.fallback is not None
    assert profile.fallback.thinking == "minimal"
    assert VoiceProfile().thinking == "minimal" and VoiceProfile().fallback is None
    setup = VoiceSetup(system="s", history=[], tools=[], profile=profile)
    sent = GeminiLiveVoice(url="wss://x", api_key="k")._setup(setup)
    assert "thinkingConfig" not in sent["generationConfig"]


async def test_the_fallback_model_opens_after_two_failed_opens_and_nothing_runs_twice() -> None:
    w = World(profile=FALLBACK)
    _, first = await w.start()
    assert first.setup.profile.model == "gemini-3.8-live"
    call = ToolCall("c1", "search_products", {"brand": "samsung", "category": "smartwatches"})
    first.emit(Resumable("h1"), InputText("وريني ساعات سامسونج"), ToolCalls((call,)))
    await asyncio.wait_for(first.replied.wait(), 5)
    first.emit(*spoken([], ["عندنا ساعة سامسونج."]))
    await w.browser.wait("turn_done")
    await asyncio.sleep(0.05)  # the turn is stored
    # A drop, then the primary will not open: the handle, a rebuild, a second rebuild.
    quota = ModelError("rate_limited", "closed 1011: quota")
    w.port.refuse(quota, ModelError("unavailable", "503"), quota)
    first.fail(ModelError("unavailable", "network"))
    second = await w.port.connection()
    profile = second.setup.profile
    assert (profile.model, profile.voice, profile.thinking) == ("gemini-4-live", "Puck", "minimal")
    assert second.setup.resume is None  # handles do not cross models
    await w.browser.wait("ready", 2)
    # The widget's playback rate follows the model serving each connection.
    assert [m["model"] for m in w.browser.of("ready")] == ["gemini-3.8-live", "gemini-4-live"]
    assert "عندنا ساعة سامسونج." in [m.content for m in second.setup.history]
    await asyncio.sleep(0.1)
    assert second.notes == [] and second.replies == []  # no greeting, no tool result again
    await w.stop()
    tools = [c for r in w.records if r.kind == "voice_turn" for c in r.tool_calls]
    assert [c.name for c in tools] == ["search_products"]
    session = next(r for r in w.records if r.kind == "voice_session")
    assert (session.fallback, session.model_id, session.voice) == (1, "gemini-4-live", "Puck")


async def test_the_widget_is_told_how_much_quieter_a_phone_plays_the_voice() -> None:
    for profile, expected in (
        (PROFILE, 0.0),
        (PROFILE.model_copy(update={"phone_gain_db": -3.0}), -3.0),
    ):
        w = World(profile=profile)
        await w.start()
        assert w.browser.of("ready")[-1]["phone_gain_db"] == expected
        await w.stop()


async def test_one_failed_open_or_no_fallback_keeps_the_model() -> None:
    w = World(profile=FALLBACK)
    w.port.refuse(ModelError("unavailable", "503"))
    _, conn = await w.start()
    assert conn.setup.profile.model == "gemini-3.8-live"
    await w.stop()
    # A setup the primary rejects switches at once; without a fallback it ends voice.
    w = World(profile=FALLBACK)
    w.port.refuse(ModelError("rejected", "thinkingLevel"))
    _, conn = await w.start()
    assert conn.setup.profile.model == "gemini-4-live"
    await w.stop()


async def test_words_typed_while_voice_is_on_are_a_turn_answered_aloud() -> None:
    w = World()
    session, conn = await w.start()
    assert w.browser.of("ready")[-1]["typed"] is True
    await session.typed("  do you have chargers?  ")
    assert conn.notes == ["do you have chargers?"]  # to the model as the visitor's words
    assert w.browser.of("heard")[-1]["text"] == "do you have chargers?"
    conn.emit(*spoken([], ["Yes, several."]))
    await w.browser.wait("turn_done")
    await w.stop()
    assert [c for _, _, c in await w.stored()] == ["do you have chargers?", "Yes, several."]


async def test_typing_over_a_reply_cuts_it_and_the_words_follow_its_end() -> None:
    w = World()
    session, conn = await w.start()
    conn.emit(InputText("hello"), AudioOut(b"\x01\x00" * 240), OutputText("Hi, I can help"))
    await w.browser.wait("said")
    await session.typed("show me phones")
    assert w.browser.of("interrupted")[-1]["turn_id"]
    assert not any(m["text"] == "show me phones" for m in w.browser.of("heard"))
    conn.emit(TurnDone())  # the provider ends the cut reply
    await w.browser.wait("turn_done")
    kinds = [m["type"] for m in w.browser.messages if m["type"] in ("turn_done", "heard")]
    assert kinds[-2:] == ["turn_done", "heard"]  # shown after the cut turn, once
    conn.emit(*spoken([], ["Here are our phones."]))
    await w.browser.wait("turn_done", 2)
    await w.stop()
    stored = [c for _, _, c in await w.stored()]
    assert stored[-2:] == ["show me phones", "Here are our phones."]


async def test_typed_words_are_capped_in_length_and_in_rate() -> None:
    w = World()
    session, conn = await w.start()
    await session.typed("a" * 2500)
    assert len(conn.notes[-1]) == 2000
    for _ in range(12):
        await session.typed("again")
    assert w.browser.of("error")[-1]["code"] == "rate_limited"
    assert len(conn.notes) == 10  # TYPED_PER_MINUTE
    await w.stop()


async def test_go_away_reconnects_between_turns() -> None:
    w = World()
    _, first = await w.start()
    first.emit(Resumable("h2"), GoAway(5.0), *spoken(["one"], ["two"]))
    second = await w.port.connection()
    assert second.setup.resume == "h2" and first.closed
    await w.stop()


async def test_the_session_cap_ends_voice_and_text_continues() -> None:
    w = World(profile=PROFILE.model_copy(update={"max_session_s": 0.3}))
    session, conn = await w.start()
    assert session.session_id in w.service.voice_active
    # While voice is open, a typed turn on the same conversation waits its turn.
    typed = TurnRequest(site_id="demo-electronics", session_id=session.session_id, message="hi")
    with pytest.raises(SessionBusy):
        await w.service.handle(typed)
    assert await asyncio.wait_for(w.task, 5) == "session_cap"
    assert w.browser.of("closed")[-1]["reason"] == "session_cap" and conn.closed
    result = await w.service.handle(typed)  # text goes on with the same conversation
    assert result.session_id == session.session_id


async def test_a_provider_that_refuses_ends_voice_with_a_clear_reason() -> None:
    w = World()
    w.port.refuse(ModelError("rejected", "bad key"))
    session = w.voice()
    assert await asyncio.wait_for(session.run(), 5) == "provider_error"
    assert w.browser.of("closed") == [{"type": "closed", "reason": "provider_error"}]
    assert session.session_id not in w.service.voice_active


async def test_audio_goes_to_the_provider_and_a_paused_mic_ends_the_stream() -> None:
    w = World()
    session, conn = await w.start()
    await session.audio(b"\x00\x01" * 1600)
    await session.mic_paused()
    await w.stop()
    assert conn.audio == [b"\x00\x01" * 1600] and conn.audio_ends == 1


def test_provider_messages_become_application_events() -> None:
    audio = "AAEA/w=="  # base64 of two samples: 256 and -256
    # at half amplitude (Gemini's speech is normalized near full scale)
    assert parse(
        {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"data": audio}}]}}}
    ) == [AudioOut(b"\x80\x00\x80\xff")]
    assert parse({"serverContent": {"interrupted": True}}) == [Interrupted()]
    assert parse({"serverContent": {"inputTranscription": {"text": "hi"}}}) == [InputText("hi")]
    assert parse({"serverContent": {"outputTranscription": {"text": "yo"}}}) == [OutputText("yo")]
    assert parse({"serverContent": {"generationComplete": True, "turnComplete": True}}) == [
        GenerationDone(),
        TurnDone(),
    ]
    call = {"toolCall": {"functionCalls": [{"id": "x", "name": "get_cart", "args": {}}]}}
    assert parse(call) == [ToolCalls((ToolCall("x", "get_cart", {}),))]
    assert parse({"toolCallCancellation": {"ids": ["x"]}}) == [ToolsCancelled(("x",))]
    usage = {
        "promptTokenCount": 700,
        "responseTokenCount": 160,
        "thoughtsTokenCount": 40,
        "promptTokensDetails": [
            {"modality": "TEXT", "tokenCount": 650},
            {"modality": "AUDIO", "tokenCount": 50},
        ],
        "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 150}],
    }
    assert parse({"usageMetadata": usage}) == [
        VoiceUsage(
            input_tokens=700, output_tokens=200, input_audio_tokens=50, output_audio_tokens=150
        )
    ]
    assert parse({"sessionResumptionUpdate": {"newHandle": "h", "resumable": True}}) == [
        Resumable("h")
    ]
    assert parse({"sessionResumptionUpdate": {"resumable": False}}) == []
    assert parse({"goAway": {"timeLeft": "12.5s"}}) == [GoAway(12.5)]


def test_the_setup_carries_the_profile_tools_and_no_history_when_resuming() -> None:
    port = GeminiLiveVoice(url="wss://x", api_key="k")
    profile = VoiceProfile(
        language_code="ar-EG",
        end_silence_ms=600,
        start_sensitivity="low",
        start_padding_ms=400,
        heard_words=("وريني",),
    )
    tool = ToolDeclaration("get_cart", "the cart", {"type": "object", "properties": {}})
    setup = VoiceSetup(
        system="S", history=[Message(role="user", content="hi")], tools=[tool], profile=profile
    )
    body = port._setup(setup)
    assert body["generationConfig"]["speechConfig"]["languageCode"] == "ar-EG"
    # Heard as Arabic or English only: auto detection turned short Gulf phrases into German.
    heard = {"languageCodes": ["ar", "en"], "customVocabulary": ["وريني"]}
    assert body["inputAudioTranscription"] == heard
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert body["realtimeInputConfig"]["automaticActivityDetection"] == {
        "silenceDurationMs": 600,
        "startOfSpeechSensitivity": "START_SENSITIVITY_LOW",
        "prefixPaddingMs": 400,
    }
    declared = body["tools"][0]["functionDeclarations"][0]
    assert declared["behavior"] == "BLOCKING" and declared["parameters"]["type"] == "OBJECT"
    assert body["sessionResumption"] == {}
    assert "x-goog-api-key" not in json.dumps(body)  # the key is a header, never the body
    resumed = port._setup(VoiceSetup(system="S", history=[], tools=[], profile=profile, resume="h"))
    assert resumed["sessionResumption"] == {"handle": "h"} and "tools" not in resumed


async def test_a_reconnecting_browser_keeps_typed_turns_out_while_the_old_connection_ends() -> None:
    w = World()
    first, _ = await w.start()
    sid = first.session_id
    second = w.voice(sid)
    await second.begin()
    first.stop("superseded")  # as the socket handler does for a reconnecting browser
    second_task = asyncio.create_task(second.run())
    await w.port.connection()
    assert await asyncio.wait_for(w.task, 5) == "superseded"
    assert sid in w.service.voice_active  # the old connection's end did not free it
    second.stop()
    await asyncio.wait_for(second_task, 5)
    assert sid not in w.service.voice_active


async def test_a_rebuild_waits_for_the_cut_turn_to_be_stored() -> None:
    # A drop with no resume handle, while the cut turn is being stored under the lease;
    # store reads yield as PostgreSQL's do.
    w = World()
    append, get = w.store.append, w.store.get

    async def slow_append(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.2)
        return await append(*args, **kwargs)

    async def slow_get(*args: Any) -> Any:
        await asyncio.sleep(0.01)
        return await get(*args)

    w.store.append, w.store.get = slow_append, slow_get  # type: ignore[method-assign, assignment]
    _, conn = await w.start()
    conn.emit(InputText("hello"), AudioOut(b"\x01\x00" * 240), OutputText("hi the"))
    await w.browser.wait("said")
    conn.fail(ModelError("unavailable", "drop"))
    rebuilt = await w.port.connection()
    # The cut turn is in the rebuilt provider session's history.
    assert [m.content for m in rebuilt.setup.history[:2]] == ["hello", "hi the"]
    await w.stop()


async def test_a_session_that_stays_busy_ends_the_connection_with_closed() -> None:
    w = World()
    _, conn = await w.start()
    w.service.voice_start = _busy  # type: ignore[method-assign]
    conn.fail(ModelError("unavailable", "drop"))  # no handle: a rebuild is needed
    assert await asyncio.wait_for(w.task, 10) == "provider_error"
    assert w.browser.of("closed")[-1] == {"type": "closed", "reason": "provider_error"}


async def _busy(*args: Any, **kwargs: Any) -> Any:
    raise SessionBusy("x")


async def test_audio_faster_than_speech_closes_the_connection() -> None:
    w = World()
    session, conn = await w.start()
    second = b"\x00\x00" * 16000
    for _ in range(4):  # a burst a stalled network could release: accepted
        await session.audio(second)
    assert not w.task.done()
    for _ in range(3):  # a longer stall released at once: dropped, the conversation goes on
        await session.audio(second)
    assert not w.task.done()
    for _ in range(30):  # far more than anyone can say
        await session.audio(second)
    assert await asyncio.wait_for(w.task, 5) == "audio_flood"
    assert len(conn.audio) < 7


async def test_a_failing_turn_record_does_not_stop_later_turns_or_a_rebuild() -> None:
    w = World()
    session, first = await w.start()
    real = session._record_turn
    calls = []

    def flaky(turn: Any, stored: bool) -> None:
        calls.append(stored)
        if len(calls) == 1:
            raise RuntimeError("record sink down")
        real(turn, stored)

    session._record_turn = flaky  # type: ignore[method-assign]
    first.emit(*spoken(["one"], ["two"]))
    await w.browser.wait("turn_done")
    first.fail(ModelError("unavailable", "drop"))  # no handle: rebuild waits on the store
    rebuilt = await w.port.connection()
    assert [m.content for m in rebuilt.setup.history[:2]] == ["one", "two"]
    rebuilt.emit(*spoken(["three"], ["four"]))
    await w.browser.wait("turn_done", 2)
    await w.stop()
    assert calls == [True, True]


async def test_the_page_the_visitor_is_on_reaches_the_voice_context() -> None:
    from tests.test_page_context import LISTING

    w = World()
    _, first = await w.start(page=LISTING)
    shown = first.setup.history[-1].content
    assert "NB-PH-002" in shown  # a product on the visitor's page, as a typed turn sees it
    first.fail(ModelError("unavailable", "drop"))  # no handle: rebuilt from the store
    rebuilt = await w.port.connection()
    assert "NB-PH-002" in rebuilt.setup.history[-1].content  # the stored page
    await w.stop()


async def test_a_page_moved_during_voice_is_kept_and_a_late_or_replayed_one_is_not() -> None:
    from tests.test_page_references import BY_PRICE, listing

    w = World()
    started = listing(BY_PRICE, rev=100)
    session, _ = await w.start(page=started)
    await session.page_changed(listing(BY_PRICE[::-1], rev=300))
    await session.page_changed(listing(BY_PRICE[:2], rev=200))  # arrived after a newer one
    scope = Scope(tenant_id=SITES[w.site].tenant_id, site_id=w.site)
    stored = await w.store.get(scope, session.session_id or "")
    assert stored is not None and stored.page is not None and stored.page.rev == 300
    await w.stop()
    # A reconnect that still carries the page voice began on starts from the newer one.
    _, again = await w.start(session_id=session.session_id, page=started)
    assert "1. NB-PH-008" in again.setup.history[-1].content
    await w.stop()


async def test_a_page_moved_mid_call_reaches_the_live_model_once_settled_and_between_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_page_references import BY_PRICE, listing
    from vagent.application import voice as voice_module

    monkeypatch.setattr(voice_module, "PAGE_SETTLE_S", 0.05)
    monkeypatch.setattr(voice_module, "PAGE_POLL_S", 0.01)
    w = World()
    started = listing(BY_PRICE, rev=100)
    session, conn = await w.start(page=started)
    # The same list again (only highlights or the trail moved) is not news.
    await session.page_changed(
        started.model_copy(update={"rev": 150, "highlighted": [BY_PRICE[0]]})
    )
    # Re-sorted while the visitor is speaking: told only after that turn is over.
    conn.emit(InputText("dearest first"))
    await w.browser.wait("heard")
    await session.page_changed(listing(BY_PRICE[:3], rev=200))
    await session.page_changed(listing(BY_PRICE[::-1], rev=300))  # settles on this one
    await asyncio.sleep(0.2)
    assert conn.context == []  # a turn is under way: context now would cut the reply
    assert conn.notes == []
    conn.emit(*spoken([], ["Here they are."]))
    await w.browser.wait("turn_done")
    await asyncio.wait_for(conn.context_added.wait(), 2)
    await asyncio.sleep(0.1)
    assert len(conn.context) == 1  # the two quick moves are told once, as the last page
    told = conn.context[0]
    assert "<page_context>" in told and "Do not reply" in told
    assert "1. NB-PH-008" in told  # the reversed order: "the first one" is the dearest now
    assert conn.notes == []  # a note would make the model answer
    # A page older than the one held (arrived late) is never told.
    await session.page_changed(listing(BY_PRICE, rev=250))
    await asyncio.sleep(0.2)
    assert len(conn.context) == 1
    await w.stop()
    kept = next(r for r in w.records if r.kind == "voice_session")
    assert (kept.page_events, kept.page_stale, kept.page_notes) == (4, 1, 1)


async def test_a_widget_mode_change_mid_call_is_told_like_a_page_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_page_references import BY_PRICE, listing
    from vagent.application import voice as voice_module

    monkeypatch.setattr(voice_module, "PAGE_SETTLE_S", 0.05)
    monkeypatch.setattr(voice_module, "PAGE_POLL_S", 0.01)
    w = World()
    started = listing(BY_PRICE, rev=100).model_copy(update={"widget": "standard"})
    session, conn = await w.start(page=started)
    assert "Widget mode: standard" in conn.setup.history[-1].content
    # The visitor shrinks the widget to its bar: same page, no products in the widget now.
    await session.page_changed(started.model_copy(update={"rev": 200, "widget": "compact"}))
    await asyncio.wait_for(conn.context_added.wait(), 2)
    assert len(conn.context) == 1
    assert "Widget mode: compact — the widget shows no" in conn.context[0]
    assert conn.notes == []  # told without asking for a reply
    await w.stop()


async def test_a_product_the_visitor_opens_over_the_page_is_told_but_not_a_step_inside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_page_references import BY_PRICE, listing
    from vagent.application import voice as voice_module
    from vagent.domain.page import QuickViewState

    monkeypatch.setattr(voice_module, "PAGE_SETTLE_S", 0.05)
    monkeypatch.setattr(voice_module, "PAGE_POLL_S", 0.01)
    w = World()
    started = listing(BY_PRICE, rev=100)
    session, conn = await w.start(page=started)
    preview = QuickViewState(product_id=BY_PRICE[1])
    await session.page_changed(started.model_copy(update={"rev": 200, "quick_view": preview}))
    await asyncio.wait_for(conn.context_added.wait(), 2)
    assert f"Quick view open: {BY_PRICE[1]}" in conn.context[0]  # "this one" is this product
    specs = preview.model_copy(update={"tab": "specs"})
    await session.page_changed(started.model_copy(update={"rev": 300, "quick_view": specs}))
    await asyncio.sleep(0.2)
    assert len(conn.context) == 1
    await session.page_changed(started.model_copy(update={"rev": 400}))  # closed
    await asyncio.sleep(0.2)
    assert len(conn.context) == 2 and "Quick view open" not in conn.context[1]
    assert conn.notes == []  # told without asking for a reply
    await w.stop()


async def test_a_language_switch_mid_call_is_told_like_a_page_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_page_references import BY_PRICE, listing
    from vagent.application import voice as voice_module

    monkeypatch.setattr(voice_module, "PAGE_SETTLE_S", 0.05)
    monkeypatch.setattr(voice_module, "PAGE_POLL_S", 0.01)
    w = World()
    started = listing(BY_PRICE, rev=100).model_copy(update={"lang": "ar"})
    session, conn = await w.start(page=started)
    assert "The visitor chose Arabic" in conn.setup.system
    # The visitor presses EN on the widget's switch: same page, the other language.
    await session.page_changed(started.model_copy(update={"rev": 200, "lang": "en"}))
    await asyncio.wait_for(conn.context_added.wait(), 2)
    assert len(conn.context) == 1
    assert "switched the chat widget to English" in conn.context[0]
    assert conn.notes == []  # told without asking for a reply
    # A later page in the same language does not repeat the switch.
    await session.page_changed(listing(BY_PRICE[::-1], rev=300).model_copy(update={"lang": "en"}))
    await asyncio.sleep(0.2)
    assert len(conn.context) == 2 and "switched" not in conn.context[1]
    await w.stop()


# --- app-owned barge-in (P9 lane B) ------------------------------------------------------

APP = VoiceProfile(interruption="app", barge_in_ms=400, barge_in_dbfs=-40)


def speech(ms: int) -> bytes:
    """A loud 16 kHz tone standing in for a voice (about -15 dBFS)."""
    t = np.arange(16 * ms) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 8000).astype("<i2").tobytes()


def quiet(ms: int) -> bytes:
    return b"\0\0" * 16 * ms


def test_the_gate_lets_through_only_speech_long_enough_to_take_over() -> None:
    gate = BargeInGate(rate=16000, min_speech_ms=400, level_dbfs=-40)
    assert not gate.push(quiet(200) + speech(200) + quiet(400))  # a backchannel
    assert gate.rejected == 1
    gate.reset()
    assert not gate.push(quiet(100) + speech(300))
    assert gate.push(speech(60) + speech(40))  # short gaps aside, 400 ms of speech
    # The provider gets the takeover from just before it began, nothing cut.
    assert len(gate.held()) >= len(quiet(100) + speech(400))
    gate.reset()
    assert gate.rejected == 1 and gate.held() == b""


def test_the_stored_reply_is_cut_where_the_visitor_stopped_hearing_it() -> None:
    assert heard_part("We have the Sony and the Bose", 0.5) == "We have the"
    assert heard_part("Sony", 0.4) == ""
    assert heard_part("We have the Sony", 1.0) == "We have the Sony"


async def test_with_app_barge_in_a_backchannel_never_reaches_the_provider() -> None:
    w = World(profile=APP)
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(3000) * 3))  # 3 s at 24 kHz
    await w.browser.wait("state")
    await session.audio(speech(200))  # "mm" while the agent talks
    await session.audio(quiet(500))
    # The provider hears silence of the same length: its stream never stops.
    assert conn.audio == [quiet(200), quiet(500)] and not w.browser.of("interrupted")
    conn.emit(OutputText("The Sony has thirty hours of battery."), TurnDone())
    await w.browser.wait("turn_done")
    await session.audio(speech(100))  # the agent is still audible: held back as well
    assert conn.audio[-1] == quiet(100)
    await w.stop()
    [record] = [r for r in w.records if r.kind == "voice_session"]
    assert record.interruption == "app" and record.barge_ins_rejected == 1
    assert record.interruptions == 0
    # The agent paused while the sound was undecided, then went on.
    holds = [m["type"] for m in w.browser.messages if m["type"] in ("hold", "release")]
    assert holds[:2] == ["hold", "release"]


async def test_with_app_barge_in_a_takeover_stops_the_agent_and_keeps_what_was_heard() -> None:
    w = World(profile=APP)
    session, conn = await w.start()
    reply = "The Sony has thirty hours of battery and great noise cancelling for flights."
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3), OutputText(reply))
    await w.browser.wait("state")
    await asyncio.sleep(0.4)  # about a tenth of the reply has played
    await session.audio(speech(500))  # "no wait, the cheaper one"
    await w.browser.wait("interrupted")
    assert conn.audio[-1][-len(speech(400)) :] == speech(500)[-len(speech(400)) :]
    sound = len(w.browser.sound)
    conn.emit(AudioOut(quiet(1000)), Interrupted(), InputText("the cheaper one"), TurnDone())
    await w.browser.wait("turn_done")
    assert len(w.browser.sound) == sound  # nothing more of the cut reply is played
    assert len(w.browser.of("interrupted")) == 1
    conn.emit(*spoken([], ["The cheapest is 700 SAR."]))
    await w.browser.wait("turn_done", 2)
    await w.stop()
    stored = await w.stored()
    assert stored[0] == ("user", "voice", "tell me about the Sony")
    role, _, cut = stored[1]
    assert role == "assistant" and cut.endswith(" …") and len(cut) < len(reply) / 2
    assert stored[2] == ("user", "voice", "the cheaper one")


async def test_a_takeover_after_the_provider_finished_still_cuts_the_stored_reply() -> None:
    w = World(profile=APP)
    session, conn = await w.start()
    reply = "The Sony has thirty hours of battery and great noise cancelling for flights."
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3))
    conn.emit(OutputText(reply), GenerationDone(), TurnDone())  # generated; still playing
    await w.browser.wait("turn_done")
    await asyncio.sleep(0.4)
    await session.audio(speech(500))
    await w.browser.wait("interrupted")
    await w.stop()
    [_, (_, _, cut)] = await w.stored()
    assert cut.endswith(" …") and len(cut) < len(reply) / 2


async def test_speech_over_the_agent_pauses_it_soon_and_a_takeover_then_stops_it() -> None:
    w = World(profile=APP)
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3))
    await w.browser.wait("state")
    await session.audio(speech(100))  # a first loud burst does not stop the agent yet
    assert not w.browser.of("hold")
    await session.audio(speech(100))  # 200 ms of speech: silent now, not yet decided
    await w.browser.wait("hold")
    assert not w.browser.of("interrupted")
    await session.audio(speech(400))  # still speaking: a takeover
    await w.browser.wait("interrupted")
    assert not w.browser.of("release")
    await w.stop()


async def test_the_microphone_is_held_until_the_browser_says_the_agents_audio_drained() -> None:
    # The room plays behind what was sent: past its due end the agent may still be heard,
    # and its last words must not reach the provider as the visitor's.
    w = World(profile=APP)
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(150)))  # 0.1 s at 24 kHz
    await w.browser.wait("state")
    await asyncio.sleep(0.5)  # due to have ended, tail included
    await session.audio(speech(100))
    assert conn.audio[-1] == quiet(100)  # still held back
    session.played_out()
    await session.audio(speech(100))
    # It has ended: straight through, after the words held over its end (never dropped).
    assert conn.audio[-1] == speech(100) + speech(100)
    await session.audio(speech(100))
    assert conn.audio[-1] == speech(100)
    await w.stop()


def test_an_undecided_run_is_released_not_rejected_and_a_rejection_says_why() -> None:
    gate = BargeInGate(rate=16000, min_speech_ms=400, level_dbfs=-40)
    assert not gate.push(speech(200), now=1.0) and gate.hearing
    assert gate.release().endswith(speech(200)) and not gate.hearing and gate.rejected == 0
    gate.push(speech(100), now=2.0)
    gate.push(quiet(400), now=2.1)  # too short, then silence: rejected
    assert gate.rejected == 1 and gate.last_rejected is not None
    ms, peak, line = gate.last_rejected
    assert ms == 100 and peak > line == -40


def test_the_agents_own_echo_is_not_speech_but_a_voice_over_it_is() -> None:
    # The agent's audio at about -15 dBFS; its echo comes back 20 dB lower (a leaky echo
    # canceller on a speaker), louder than the fixed -40 dBFS level on its own: the line
    # follows the agent, 10 dB above that echo.
    agent = speech(2000)
    echo = (np.frombuffer(agent, "<i2") // 10).astype("<i2").tobytes()
    gate = BargeInGate(rate=16000, min_speech_ms=400, level_dbfs=-40, agent_db=-10)
    gate.playing(agent, 16000, at=10.0)
    assert gate.threshold(10.5) == pytest.approx(-25.2, abs=0.1)
    assert not gate.push(echo[: 32 * 1000], now=10.5)
    assert gate.push(speech(500), now=11.5)  # the visitor, as loud as the agent
    # Just after it stopped, its echo still coming back is made silent; a voice is not.
    assert gate.floor(echo[:640], now=12.5) == bytes(640)
    assert gate.floor(speech(20), now=12.5) == speech(20)
    # Once the agent's audio has played out, the fixed level applies again.
    assert gate.threshold(14.5) == -40


async def test_without_pause_on_speech_the_agent_plays_on_until_decided() -> None:
    w = World(profile=APP.model_copy(update={"pause_on_speech": False}))
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3))
    await w.browser.wait("state")
    await session.audio(speech(200))
    await session.audio(quiet(500))
    await w.stop()
    assert not w.browser.of("hold") and not w.browser.of("release")


@pytest.mark.parametrize(
    ("text", "backchannel"),
    [
        ("آه", True),
        ("أيوَه.", True),
        ("ممممم", True),
        ("Uh-huh.", True),
        ("تمام تمام", True),
        ("تمام، أضفها", False),  # starts like one; the utterance is a request
        ("لا استنى", False),
        ("stop", False),
        ("٣ قطع", False),
        ("", False),
    ],
)
def test_only_an_acknowledgement_counts_as_a_backchannel(text: str, backchannel: bool) -> None:
    assert is_backchannel(text) is backchannel


# --- word evidence on the native lane (D-086) ---------------------------------------------

WORDS = APP.model_copy(update={"barge_in_words": True})


async def test_held_speech_whose_words_are_a_backchannel_never_reaches_the_provider() -> None:
    from tests.fake_speech import FakeStt

    stt = FakeStt()
    w = World(profile=WORDS, words=stt)
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3))
    await w.browser.wait("state")
    await session.audio(speech(500))  # long enough to take over: its words decide
    side = await stt.stream()
    await session.audio(speech(200))
    side.say("طيب")
    await w.browser.wait("release")
    await w.stop()
    assert all(chunk == bytes(len(chunk)) for chunk in conn.audio)  # silence only
    assert not w.browser.of("interrupted")
    assert sum(map(len, side.audio)) >= len(speech(600))  # the side STT heard the held speech
    [record] = [r for r in w.records if r.kind == "voice_session"]
    assert record.backchannels == 1 and record.side_stt_s >= 0.6 and record.interruptions == 0


async def test_held_speech_whose_words_take_over_reaches_the_provider_whole() -> None:
    from tests.fake_speech import FakeStt

    stt = FakeStt()
    w = World(profile=WORDS, words=stt)
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3))
    await w.browser.wait("state")
    said = [speech(500), speech(300), speech(200)]
    await session.audio(said[0])
    side = await stt.stream()
    await session.audio(said[1])
    await session.audio(said[2])
    side.say("لا استنى، الأرخص")
    await w.browser.wait("interrupted")
    await asyncio.sleep(0.05)
    await w.stop()
    sent = b"".join(conn.audio)
    held = b"".join(said)
    assert sent.endswith(held)  # replayed from its start: nothing of the request is cut


async def test_held_speech_without_words_takes_over_after_the_wait() -> None:
    from tests.fake_speech import FakeStt

    stt = FakeStt()
    w = World(profile=WORDS, words=stt)
    session, conn = await w.start()
    conn.emit(InputText("tell me about the Sony"), AudioOut(quiet(4000) * 3))
    await w.browser.wait("state")
    await session.audio(speech(500))
    for _ in range(14):  # 1.4 s more of speech; the side STT says nothing
        await session.audio(speech(100))
        await asyncio.sleep(0.1)
    await w.browser.wait("interrupted")
    await w.stop()


async def test_a_running_call_is_kept_open_then_closed_by_its_last_reply() -> None:
    sent: list[dict[str, Any]] = []

    class Socket:
        async def send(self, text: str) -> None:
            sent.append(json.loads(text))

    conn = GeminiLiveConnection(cast(Any, Socket()), "BLOCKING")
    await conn.send_tool_replies([ToolReply("c1", "delegate", {}, when="idle", final=False)])
    await conn.send_tool_replies([ToolReply("c1", "delegate", {}, when="silent")])
    await conn.send_tool_replies([ToolReply("c2", "get_policy", {})])
    running, closed, blocking = (m["toolResponse"]["functionResponses"][0] for m in sent)
    assert (running["scheduling"], running["willContinue"]) == ("WHEN_IDLE", True)
    assert (closed["scheduling"], closed["willContinue"]) == ("SILENT", False)
    assert "scheduling" not in blocking and "willContinue" not in blocking


async def test_added_context_is_a_user_turn_the_model_does_not_answer() -> None:
    sent: list[dict[str, Any]] = []

    class Socket:
        async def send(self, text: str) -> None:
            sent.append(json.loads(text))

    await GeminiLiveConnection(cast(Any, Socket()), "BLOCKING").add_context("page")
    assert sent == [
        {
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": "page"}]}],
                "turnComplete": False,
            }
        }
    ]


async def test_a_store_guide_reaches_a_call_as_its_subject_comes_up() -> None:
    world = World()
    guides = [
        Guide(key="phones", when="w", words=["phone*"], text="Ask about the camera."),
        Guide(key="audio", when="w", words=["headphone*"], text="Ask about the fit."),
    ]
    world.service._guides = {world.site: StoreGuide(guides={g.key: g for g in guides})}
    _, conn = await world.start()

    # With the first result: in time for the answer that speaks of it.
    call = ToolCall(id="c1", name="search_products", arguments={"query": "phone"})
    conn.emit(InputText("phone please"), ToolCalls((call,)))
    await asyncio.wait_for(conn.replied.wait(), 5)
    assert conn.replies[0].content["store_guide"] == "Ask about the camera."
    conn.emit(TurnDone())
    await world.browser.wait("turn_done")
    assert conn.context == []  # given once

    # A turn without a tool gets it afterwards, for the next answer; nothing is asked for.
    conn.emit(InputText("and headphones?"), OutputText("In fit."), TurnDone())
    await asyncio.wait_for(conn.context_added.wait(), 5)
    assert "Ask about the fit." in conn.context[0] and conn.notes == []
    await world.stop()
