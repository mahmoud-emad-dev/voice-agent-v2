"""Play the voice_v0 clips to the agent through the real voice path and score what it did.

  uv run python -m evals.voice.run --clips DIR --key-file KEY --out run.jsonl
      [--only v-s01,v-t08] [--model gemini-4-live] [--repeats 3] [--parallel 1]
      [--vad start_sensitivity=low,start_padding_ms=500] [--echo-gain 0.03]
      [--sites-extra sites.toml --commerce-secrets DIR]   # for clips on a WooCommerce site
      [--manifest evals/voice/voice_r2.yaml --site SITE --suffix -h]  # a language set

A clip without a `site` is played on `--site`; `--suffix` picks the recordings of a set
(`<id>-h.wav`, the owner's phone) over the synthetic ones under the same ids.

Each clip is streamed as a microphone would (100 ms frames in real time, silence before and
after, never a gap) into a VoiceSession on the configured realtime provider, with the same
TurnService, tools and checks as text. Nothing here imitates the provider: this is the
measurement of the native lane, and the cascade lane (P9) is meant to be measured with the
same clips and the same scoring.

Answer clips (`turn: answer`) are scored with the text sets' checker (evals/tools/checks.py)
on what the agent said and the tools it called, and on entity accuracy: each entity must
appear in what the provider heard or in the tool arguments it derived from it.

Clips with a `reply` language and no task (voice_r2) are scored on language and recognition
only: no wrong-language transcript or reply (evals/voice/language.py), every entity and
number heard. Egyptian words in an Arabic reply of a Gulf/Saudi site are dialect drift,
counted apart and not in the pass. Each answer also has its stages from the end of speech:
the provider's last transcript piece, the first tool start and end, the first audio.

Turn-taking clips are played while the agent answers a long question (v-s02): `ignore` clips
must not interrupt it, `interrupt` clips must. Each is played `--repeats` times at different
moments of the answer. The agent's own voice is always mixed back into the microphone at
`--echo-gain` (default -30 dB, what an echo canceller leaves); `echo` clips are that alone.
Answers get a second, spoken-form score too: number words read as digits, since the text
checks expect "20 seconds" where speech says "twenty seconds"; the strict score stays first.

Timings are taken here, at the server: the end of the clip to the first audio the provider
returned. What a visitor hears adds the network and the browser's playback buffer (the
browser reports those itself, per turn: voice_client records).
"""

import argparse
import asyncio
import hashlib
import json
import re
import resource
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from evals.tools.checks import score
from evals.voice import audio
from evals.voice.language import UNITS, allowed_terms, check, egyptian_words
from evals.voice.synth import normalize
from vagent.adapters.outbound.commerce.woocommerce import WooCatalog
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.adapters.outbound.speech.deepgram import DeepgramStt
from vagent.adapters.outbound.speech.groq import GroqOrpheusTts, GroqWhisperStt, tts_parts
from vagent.adapters.outbound.speech.inworld import InworldTts
from vagent.adapters.outbound.voice.gemini_live import GeminiLiveVoice
from vagent.application.cascade import CascadeSession, CascadeSetup
from vagent.application.catalog_sync import build_catalog
from vagent.application.interruption import WORDS_WAIT_S
from vagent.application.ports import CatalogSnapshot, ModelError
from vagent.application.services.catalog import CatalogService
from vagent.application.speech import SttConfig, STTPort, TTSPort, TtsVoice, catalog_keyterms
from vagent.application.turn_service import TurnService
from vagent.application.voice import VoiceClient, VoicePricing, VoiceSession
from vagent.bootstrap import (
    build_commerce,
    build_model,
    build_turn_service,
    load_catalogs,
    load_sites,
    woo_client,
)
from vagent.config import Settings
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope, SessionMessage
from vagent.domain.sites import Site, VoiceProfile
from vagent.domain.turns import TurnRequest

HERE = Path(__file__).parent
MANIFEST = HERE / "voice_v0.yaml"
SETS = {
    "shop_v1": HERE.parent / "e2e" / "shop_v1.yaml",
    "docs_v1": HERE.parent / "e2e" / "docs_v1.yaml",
}
PAGES = HERE.parent / "tools" / "pages.yaml"
RATE = 16000
FRAME = 1600  # 100 ms
LONG_ANSWER = "v-s02"  # the question whose answer turn-taking clips are played over
OFFSETS_S = (0.6, 1.4, 2.2)  # after the answer's first audio
# The agent's own voice at the microphone: what remains after the browser's echo
# cancellation (about -30 dB) by default; 0.3 is a speaker with no cancellation at all
# (the widget then mutes the microphone while the agent speaks).
ECHO_GAIN = 0.03
CASCADE_FIELDS = {
    "speech_end_to_heard_ms",
    "heard_to_first_text_ms",
    "heard_to_first_sentence_ms",
    "heard_to_reply_ms",
    "heard_to_first_audio_ms",
    "takeover_to_first_audio_ms",
    "audio_out_ms",
    "interrupted",
    "stream_matches_reply",
}


class Ear(VoiceClient):
    """The browser's side of the connection: what came back, and when."""

    def __init__(self) -> None:
        self.events: list[tuple[str, float, dict[str, Any]]] = []
        self.audio_at: list[tuple[float, int]] = []  # (arrival, bytes)
        self.echo = np.zeros(0, dtype=np.float32)  # agent audio still "playing", at 16 kHz
        self.changed = asyncio.Event()

    async def audio(self, pcm: bytes) -> None:
        self.audio_at.append((time.monotonic(), len(pcm)))
        voice = audio.resample(audio.from_pcm16(pcm), 24000, RATE)
        self.echo = np.concatenate([self.echo, voice.astype(np.float32)])
        self.changed.set()

    async def message(self, kind: str, **fields: Any) -> None:
        if kind == "interrupted":
            self.echo = np.zeros(0, dtype=np.float32)  # the browser drops queued audio
        self.events.append((kind, time.monotonic(), fields))
        self.changed.set()

    def of(self, kind: str, since: float = 0.0) -> list[tuple[float, dict[str, Any]]]:
        return [(t, f) for k, t, f in self.events if k == kind and t >= since]

    def first_audio(self, since: float) -> float | None:
        return next((t for t, _ in self.audio_at if t >= since), None)

    def audio_seconds(self, since: float) -> float:
        return sum(n for t, n in self.audio_at if t >= since) / 48000

    async def until(self, test: Any, within: float) -> bool:
        deadline = time.monotonic() + within
        while not test():
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), left)
            except TimeoutError:
                return False
        return True


class Mic:
    """A microphone that never stops: queued clips, else silence; optionally the echo of the
    agent's own voice mixed in."""

    def __init__(self, session: VoiceSession, ear: Ear, echo: bool = False) -> None:
        self.session, self.ear, self.echo = session, ear, echo
        self.echo_gain = ECHO_GAIN
        self.queue: list[tuple[str, np.ndarray]] = []
        self.marks: dict[str, float] = {}
        self.marked = asyncio.Event()

    def say(self, name: str, clip: np.ndarray) -> None:
        self.queue.append((name, clip))

    async def run(self) -> None:
        current: np.ndarray | None = None
        name, pos, tick = "", 0, time.monotonic()
        while True:
            if current is None and self.queue:
                name, current = self.queue.pop(0)
                pos = 0
                self.marks[name + "_start"] = time.monotonic()
            frame = np.zeros(FRAME, dtype=np.float32)
            if current is not None:
                part = current[pos : pos + FRAME]
                frame[: len(part)] = part
                pos += FRAME
                if pos >= len(current):
                    current = None
                    self.marks[name + "_end"] = time.monotonic()
                    self.marked.set()
            played = self.ear.echo[:FRAME]  # what the speaker plays during this frame
            self.ear.echo = self.ear.echo[FRAME:]
            if self.echo and len(played):
                frame[: len(played)] += self.echo_gain * played
            await self.session.audio(audio.to_pcm16(np.clip(frame, -1, 1)))
            tick += 0.1
            await asyncio.sleep(max(0.0, tick - time.monotonic()))

    async def said(self, name: str, within: float = 30) -> float:
        async with asyncio.timeout(within):
            while name + "_end" not in self.marks:
                self.marked.clear()
                await self.marked.wait()
        return self.marks[name + "_end"]


class World:
    """Sites, services and the provider: built once per run."""

    def __init__(self, args: argparse.Namespace) -> None:
        commerce: dict[str, Any] = (
            {"secrets_dir": args.commerce_secrets} if args.commerce_secrets else {}
        )
        self.lane: str = args.lane
        if self.lane == "cascade":  # the text model the cascade's turns call: VAGENT_MODEL__*
            self.settings = Settings(_env_file=None, commerce=commerce)
        else:  # native voice turns never call the text model
            self.settings = Settings(_env_file=None, model={"tools": True}, commerce=commerce)
        self.sites = load_sites(extra=args.sites_extra)
        self.store = InMemorySessionStore(idle_ttl_s=3600, max_sessions=500)
        self.records: list[Any] = []
        self.port = GeminiLiveVoice(
            url=self.settings.voice.url, api_key=args.key_file.read_text().strip()
        )
        v = self.settings.voice
        self.pricing = VoicePricing(
            v.price_text_in_per_m,
            v.price_audio_in_per_m,
            v.price_text_out_per_m,
            v.price_audio_out_per_m,
        )
        self.model = args.model
        self.echo_gain = args.echo_gain
        # Where the long question turn-taking clips are played over lives (voice_v0's clips).
        self.base_clips: Path | None = args.base_clips
        # Provider turn settings under test: "start_sensitivity=low,start_padding_ms=400".
        self.vad: dict[str, Any] = {}
        for pair in filter(None, args.vad.split(",")):
            name, _, value = pair.partition("=")
            self.vad[name] = int(value) if value.isdigit() else value
        self.shop_carts: dict[str, str] = {}
        self.service: TurnService | None = None
        self.catalogs: dict[str, CatalogService] = {}
        # Latin words an Arabic reply may keep, per site: the catalog's brand and product names.
        self.allowed: dict[str, frozenset[str]] = {}
        # Native lane + barge_in_words: the side speech-to-text that hears held speech.
        self.words: GroqWhisperStt | None = None
        self.words_wait_s: float = args.words_wait or WORDS_WAIT_S
        if self.lane == "native" and args.stt_key_file:
            key = args.stt_key_file.read_text().strip()
            self.words = GroqWhisperStt(api_key=key, model=args.stt_model or "whisper-large-v3")
        if self.lane == "cascade":
            # The challenger pair (Groq, eval only) or the production pair (Deepgram + Inworld),
            # each from its own key file; the run uses the same clips and scoring either way.
            stt_key = args.stt_key_file.read_text().strip()
            self.stt: STTPort = (
                DeepgramStt(api_key=stt_key, model=args.stt_model or "nova-3")
                if args.stt == "deepgram"
                else GroqWhisperStt(api_key=stt_key, model=args.stt_model or "whisper-large-v3")
            )
            self.tts: TTSPort
            if args.tts == "inworld":
                tts_key = (args.tts_key_file or args.stt_key_file).read_text().strip()
                self.tts = InworldTts(api_key=tts_key)
            else:
                self.tts = BudgetedTts(GroqOrpheusTts(api_key=stt_key), args.tts_budget)
            self.stt_language: str = args.stt_language
            self.tts_voice: str | None = args.tts_voice

    async def start(self) -> None:
        catalogs = load_catalogs(self.sites)
        shops = build_commerce(self.sites, self.settings.commerce)
        for site_id, shop in shops.items():  # a live shop: its catalog as synchronized now
            source = WooCatalog(woo_client(self.sites[site_id], self.settings.commerce))
            snapshot = CatalogSnapshot(1, await source.products(), await source.categories())
            await source.aclose()
            catalogs[site_id] = CatalogService(build_catalog(snapshot, self.sites[site_id]))
            self.shop_carts[site_id] = (await shop.read_cart(None)).handle
        self.catalogs = catalogs
        for site_id, service in catalogs.items():
            c = service.catalog
            names = [b.name for b in c.brands] + [line for b in c.brands for line in b.lines]
            self.allowed[site_id] = allowed_terms(names + [p.name.en for p in c.products])
        text_model = build_model(self.settings.model) if self.lane == "cascade" else FakeTextModel()
        self.service = build_turn_service(
            self.settings,
            text_model,
            sessions=self.store,
            record=self.records.append,
            sites=self.sites,
            catalogs=catalogs,
            commerce=shops,
        )

    def profile(self, site: Site) -> VoiceProfile:
        base = site.voice or VoiceProfile()
        thinking = "minimal" if self.model.startswith("gemini-4") else None
        update = {"model": self.model, "thinking": thinking} | self.vad
        return VoiceProfile.model_validate(base.model_dump() | update)

    async def session(self, site_id: str, case: dict[str, Any]) -> tuple[Any, Ear]:
        assert self.service is not None
        site = self.sites[site_id]
        session_id = None
        if case.get("history"):
            key = (await self.store.create(Scope(tenant_id=site.tenant_id, site_id=site_id))).key
            now = datetime.now(UTC)
            await self.store.append(key, [SessionMessage(**m, at=now) for m in case["history"]])
            session_id = key.session_id
        page = None
        if case.get("page"):
            page = PageState.model_validate(
                yaml.safe_load(PAGES.read_text(encoding="utf-8"))[case["page"]]
            )
        ear = Ear()
        request = TurnRequest(
            site_id=site_id,
            session_id=session_id,
            message="voice",
            page=page,
            shop_cart=self.shop_carts.get(site_id),
        )
        if self.lane == "cascade":
            return self.cascade(site, request, ear), ear
        voice = VoiceSession(
            port=self.port,
            service=self.service,
            request=request,
            profile=self.profile(site),
            client=ear,
            record=self.records.append,
            pricing=self.pricing,
            words=self.words,
            words_config=self.words_config(site),
            words_wait_s=self.words_wait_s,
        )
        return voice, ear

    def words_config(self, site: Site) -> SttConfig:
        """As the voice socket gives it: the site's language, pinned (auto detection fails on
        one-word utterances: "زين زين" came back as German)."""
        profile = self.profile(site)
        catalog = self.catalogs.get(site.site_id)
        keyterms = catalog_keyterms(catalog.catalog) if catalog else ()
        language = profile.stt_language or profile.language_code or "multi"
        return SttConfig(language=language, keyterms=keyterms)

    def cascade(self, site: Site, request: TurnRequest, ear: Ear) -> CascadeSession:
        """As the voice socket builds it (adapters/inbound/http/voice.py), on the challenger
        providers."""
        profile = self.profile(site)
        language = profile.language_code or "multi"
        catalog = self.catalogs.get(site.site_id)
        keyterms = catalog_keyterms(catalog.catalog) if catalog else ()
        stt_language = language if self.stt_language == "pinned" else "multi"
        return CascadeSession(
            stt=self.stt,
            tts=self.tts,
            service=self.service,  # type: ignore[arg-type]
            request=request,
            setup=CascadeSetup(
                stt=SttConfig(language=stt_language, keyterms=keyterms),
                voice=TtsVoice(voice=self.tts_voice, language=language),
                barge_in_ms=profile.barge_in_ms,
                barge_in_dbfs=profile.barge_in_dbfs,
                pause_on_speech=profile.pause_on_speech,
                barge_in_words=profile.barge_in_words,
            ),
            client=ear,
            record=self.records.append,
        )


class BudgetedTts:
    """The speech engine within the free tier: at most one request per `gap_s` (10 a
    minute) and `budget` requests in the run; past the budget, or at the provider's first
    rate limit, every request fails at once and the run is stopped."""

    def __init__(self, tts: GroqOrpheusTts, budget: int, gap_s: float = 6.5) -> None:
        self._tts, self.budget, self._gap_s = tts, budget, gap_s
        self.model, self.rate = tts.model, tts.rate
        self.requests = 0
        self.stopped: str | None = None
        self._last = 0.0

    async def speak(self, text: str, voice: TtsVoice) -> Any:
        for part in tts_parts(text):
            if self.stopped or self.requests >= self.budget:
                self.stopped = self.stopped or "budget"
                raise ModelError("rate_limited", f"stopped: {self.stopped}")
            await asyncio.sleep(max(0.0, self._last + self._gap_s - time.monotonic()))
            self._last = time.monotonic()
            self.requests += 1
            try:
                async for pcm in self._tts.speak(part, voice):
                    yield pcm
            except ModelError as error:
                if error.kind == "rate_limited":
                    self.stopped = f"provider 429: {error}"
                raise


_UNITS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
)
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70}
_EN = (
    {w: n for n, w in enumerate(_UNITS.split())}
    | _TENS
    | {"eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000}
)
_EN_ALT = "|".join(_EN)
_EN_RUN = re.compile(rf"\b(?:{_EN_ALT})(?:(?:\s+and\s+|[\s-]+)(?:{_EN_ALT}))*\b", re.I)
_AR = {
    "واحد": 1, "اتنين": 2, "اثنين": 2, "تلاتة": 3, "ثلاثة": 3, "تلات": 3, "ثلاث": 3, "اربعة": 4,
    "أربعة": 4, "اربع": 4, "أربع": 4, "خمسة": 5, "خمس": 5, "ستة": 6, "ست": 6, "سبعة": 7, "سبع": 7,
    "تمانية": 8, "ثمانية": 8, "تسعة": 9, "تسع": 9, "عشرة": 10, "عشر": 10, "عشرين": 20,
    "تلاتين": 30, "ثلاثين": 30, "اربعين": 40, "أربعين": 40, "خمسين": 50, "ستين": 60, "مية": 100,
    "ميه": 100, "مائة": 100, "مئة": 100,
}  # fmt: skip
_AR_ALT = "|".join(sorted(_AR, key=len, reverse=True))
# Arabic attaches "و" (and) and "ال" (the) to the word: kept, the number after them.
_AR_WORD = re.compile(rf"(?<!\w)(و?(?:ال)?)({_AR_ALT})(?!\w)")


def _en_value(match: re.Match[str]) -> str:
    total, part = 0, 0
    for word in re.findall(r"[a-z]+", match.group(0).lower()):
        n = _EN.get(word)
        if n is None:  # "and"
            continue
        if n == 100:
            part = max(part, 1) * 100
        elif n == 1000:
            total, part = total + max(part, 1) * 1000, 0
        else:
            part += n
    return str(total + part)


def spoken_digits(text: str) -> str:
    """Number words as digits ("twenty seconds" -> "20 seconds", "خمس ثواني" -> "5 ثواني"): a
    reply heard as speech says numbers in words where text writes digits."""
    text = _EN_RUN.sub(_en_value, text)
    return _AR_WORD.sub(lambda m: f"{m.group(1)} {_AR[m.group(2)]}".lstrip(), text)


def load_clip(clips: Path, clip_id: str, suffix: str = "") -> np.ndarray:
    signal, rate = audio.read_wav(clips / f"{clip_id}{suffix}.wav")
    return audio.resample(signal, rate, RATE) if rate != RATE else signal


def case_of(clip: dict[str, Any]) -> dict[str, Any]:
    """The text case a clip speaks (history, page, expect), or the clip's own `expect`."""
    if "task" not in clip:
        return {"expect": clip.get("expect", {})}
    name, case_id = clip["task"].split("/")
    cases = yaml.safe_load(SETS[name].read_text(encoding="utf-8"))
    return next(c["vars"] for c in cases if c["vars"]["case_id"] == case_id)


async def connect(voice: VoiceSession, ear: Ear) -> asyncio.Task[Any]:
    await voice.begin()
    task = asyncio.create_task(voice.run())
    if not await ear.until(lambda: ear.of("ready") or task.done(), 20):
        raise RuntimeError("no ready")
    if task.done():
        raise RuntimeError(f"closed: {task.result()}")
    return task


async def answer(
    world: World, clips: Path, clip: dict[str, Any], suffix: str = ""
) -> dict[str, Any]:
    case = case_of(clip)
    voice, ear = await world.session(clip["site"], case)
    task = await connect(voice, ear)
    mic = Mic(voice, ear)
    feeder = asyncio.create_task(mic.run())
    seen = len(world.records)
    try:
        await asyncio.sleep(0.5)
        mic.say("clip", load_clip(clips, clip["id"], suffix))
        end = await mic.said("clip")
        start = mic.marks["clip_start"]
        # Done when a turn that began after the clip started has finished and the agent
        # has been quiet for a moment (a pause may split the request into two turns).
        await ear.until(lambda: bool(ear.of("turn_done", start)), 40)
        await asyncio.sleep(2.5)
    finally:
        voice.stop()
        await task
        feeder.cancel()
    if world.lane == "cascade":  # the text turns of this voice session: tools, events, cost
        turns = [
            r for r in world.records[seen:] if r.kind == "turn" and r.session_id == voice.session_id
        ]
    else:
        turns = [
            r
            for r in world.records[seen:]
            if r.kind == "voice_turn" and r.connection_id == voice.connection_id
        ]
    heard = "".join(f["text"] for _, f in ear.of("heard", start))
    reply = "".join(f["text"] for _, f in ear.of("said", start))
    calls = [c.model_dump() for t in turns for c in t.tool_calls]
    events = [e.model_dump() for t in turns for e in t.events]
    first = ear.first_audio(end)
    early = ear.first_audio(start)
    row: dict[str, Any] = {
        "id": clip["id"],
        "kind": "answer",
        "site": clip["site"],
        "condition": clip.get("condition"),
        "task": clip.get("task"),
        "lang": clip.get("lang"),
        "dialect": clip.get("dialect"),
        "heard": heard,
        "reply": reply,
        "tools": [(c["name"], c["status"], c.get("args")) for c in calls],
        "speech_end_to_first_audio_ms": round((first - end) * 1000) if first else None,
        "answered_before_speech_end": early is not None and early < end,
        "turns": len(turns),
        "cost_usd": round(sum(t.cost_usd or 0 for t in turns), 6),
        "tool_silence_ms": [
            t.tool_silence_ms for t in turns if getattr(t, "tool_silence_ms", None) is not None
        ],
        "spoke_before_tool": [
            t.spoke_before_tool for t in turns if getattr(t, "spoke_before_tool", None) is not None
        ],
        "cascade": [
            r.model_dump(include=CASCADE_FIELDS)
            for r in world.records[seen:]
            if r.kind == "cascade_turn" and r.connection_id == voice.connection_id
        ],
    }
    row["entities"] = entities(clip.get("entities", []), heard, calls)
    row["events"] = events  # kept so a row can be scored again
    row["stages_ms"] = stages(ear, start, end)
    if "reply" in clip and "task" not in clip:  # a language clip: language and recognition
        row |= language(world, clip, heard, reply, calls)
        ok = not (row["wrong_heard"] or row["wrong_reply"]) and all(row["entities"].values())
        ok = ok and all(row["numbers"].values())
        return row | {"pass": ok, "spoken_pass": ok}
    # A case whose page is a raw context text (not a page state) cannot be given to the
    # voice path as it is to a typed turn: not comparable with the text run.
    row["comparable"] = "page_context" not in case
    spoken = score(spoken_digits(reply), calls, case.get("expect", {}), events)
    return (
        row | score(reply, calls, case.get("expect", {}), events) | {"spoken_pass": spoken["pass"]}
    )


def entities(wanted: list[str], heard: str, calls: list[dict[str, Any]]) -> dict[str, bool]:
    """Each entity found in the provider's transcript or the tool arguments derived from it
    (an English product name said in Arabic may be transcribed in Arabic letters, and still
    reach the tool in Latin ones)."""
    said = normalize(heard + " " + json.dumps([c.get("args") for c in calls], ensure_ascii=False))
    return {e: normalize(e) in said for e in wanted}


def stages(ear: Ear, start: float, end: float) -> dict[str, int | None]:
    """When each stage the server sees happened, in ms after the end of the clip: the
    provider's last transcript piece before its first audio (it marks no final one), the
    first tool start and end, the first audio. Negative: before the clip ended."""
    first = ear.first_audio(end)
    heard = [t for t, _ in ear.of("heard", start) if first is None or t <= first]
    tools = ear.of("tool", start)
    began = next((t for t, f in tools if f["status"] == "started"), None)
    done = next((t for t, f in tools if f["status"] != "started"), None)

    def ms(at: float | None) -> int | None:
        return round((at - end) * 1000) if at is not None else None

    return {
        "heard_last": ms(heard[-1] if heard else None),
        "tool_start": ms(began),
        "tool_end": ms(done),
        "first_audio": ms(first),
    }


def numbers(wanted: list[str], heard: str, calls: list[dict[str, Any]]) -> dict[str, bool]:
    """Each number heard as that number, in digits or in words (as the spoken score reads
    them), in the transcript or the tool arguments: 3000 is not found in 30000."""
    said = spoken_digits(heard) + " " + json.dumps([c.get("args") for c in calls])
    found = {int(d) for d in re.findall(r"\d+", re.sub(r"(?<=\d)[,٬](?=\d)", "", said))}
    return {n: int(n) in found for n in wanted}


def language(
    world: World, clip: dict[str, Any], heard: str, reply: str, calls: list[dict[str, Any]]
) -> dict[str, Any]:
    """The clip's language findings: transcript, reply, dialect, numbers."""
    allowed = world.allowed.get(clip["site"], UNITS) | allowed_terms(clip.get("entities", []))
    lang = clip["lang"] if clip.get("lang") in ("ar", "en") else "mixed"
    on_heard, on_reply = check(heard, lang, allowed), check(reply, clip["reply"], allowed)
    gulf = world.sites[clip["site"]].dialect in ("saudi", "gulf")
    return {
        "group": clip.get("group"),
        "expected_reply": clip["reply"],
        "wrong_heard": on_heard["wrong"],
        "wrong_reply": on_reply["wrong"],
        "heard_check": on_heard,
        "reply_check": on_reply,
        "dialect_drift": egyptian_words(reply) if gulf and clip["reply"] == "ar" else [],
        "numbers": numbers([str(n) for n in clip.get("numbers", [])], heard, calls),
    }


async def turn_taking(
    world: World, clips: Path, clip: dict[str, Any], offset: float
) -> dict[str, Any]:
    voice, ear = await world.session(clip["site"], {})
    task = await connect(voice, ear)
    mic = Mic(voice, ear, echo=clip.get("condition") == "echo")
    mic.echo_gain = clip.get("echo_gain", world.echo_gain)
    feeder = asyncio.create_task(mic.run())
    row: dict[str, Any] = {
        "id": clip["id"],
        "kind": clip["turn"],
        "condition": clip.get("condition"),
        "offset_s": offset,
    }
    try:
        await asyncio.sleep(0.5)
        mic.say("question", load_clip(world.base_clips or clips, LONG_ANSWER))  # no suffix
        asked = await mic.said("question")
        if not await ear.until(lambda: ear.first_audio(asked) is not None, 20):
            return row | {"valid": False, "why": "no answer"}
        answer_at = ear.first_audio(asked) or asked
        await asyncio.sleep(max(0.0, answer_at + offset - time.monotonic()))
        played = time.monotonic()
        if clip.get("condition") != "echo":
            mic.say("clip", load_clip(clips, clip["id"]))
        await asyncio.sleep(5.0)
    finally:
        voice.stop()
        await task
        feeder.cancel()
    # Valid only if the agent was still speaking (by playback time) when the clip began.
    speaking_until = answer_at + ear.audio_seconds(asked)
    cut = ear.of("interrupted", played)
    held = ear.of("hold", played)
    row |= {
        "valid": played < speaking_until,
        "answer_audio_s": round(ear.audio_seconds(asked), 1),
        "interrupted": bool(cut),
        "clip_start_to_interrupted_ms": round((cut[0][0] - played) * 1000) if cut else None,
        # App-owned barge-in with pause_on_speech: when the agent fell silent (undecided).
        "clip_start_to_hold_ms": round((held[0][0] - played) * 1000) if held else None,
        # Every pause and how long it lasted (hold to release; a takeover ends the last one).
        "holds": len(held),
        "pause_ms": [
            round((end - start) * 1000)
            for (start, _), (end, _) in zip(held, ear.of("release", played), strict=False)
        ],
        "heard_after": "".join(f["text"] for _, f in ear.of("heard", played)),
    }
    row["pass"] = row["interrupted"] == (clip["turn"] == "interrupt")
    return row


def usage_now() -> tuple[float, int]:
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime, used.ru_maxrss  # CPU seconds, peak RSS (KiB)


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def by_group(answers: list[dict[str, Any]]) -> dict[str, Any]:
    """A language set's answers per group: wrong-language events, dialect drift, recognition."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in answers:
        if "group" in r:
            groups[r["group"]].append(r)
    out = {}
    for name, rs in sorted(groups.items()):
        hits = [v for r in rs for v in r["entities"].values()]
        nums = [v for r in rs for v in r["numbers"].values()]
        out[name] = {
            "n": len(rs),
            "pass": sum(r["pass"] for r in rs),
            "wrong_heard": sum(r["wrong_heard"] for r in rs),
            "wrong_reply": sum(r["wrong_reply"] for r in rs),
            "dialect_drift": sum(bool(r["dialect_drift"]) for r in rs),
            "entities": f"{sum(hits)}/{len(hits)}",
            "numbers": f"{sum(nums)}/{len(nums)}",
        }
    return out


def stage_summary(answers: list[dict[str, Any]]) -> dict[str, Any]:
    """p50/p95 of each stage over the answers that reached it."""
    out = {}
    for stage in ("heard_last", "tool_start", "tool_end", "first_audio"):
        values = [r["stages_ms"][stage] for r in answers if r["stages_ms"][stage] is not None]
        out[stage] = {"p50": pct(values, 0.5), "p95": pct(values, 0.95), "n": len(values)}
    return out


def summary(
    rows: list[dict[str, Any]], world: World, wall_s: float, cpu_s: float, rss_kib: int
) -> dict[str, Any]:
    answers = [r for r in rows if r["kind"] == "answer" and "error" not in r]
    latency = [
        r["speech_end_to_first_audio_ms"]
        for r in answers
        if r["speech_end_to_first_audio_ms"] is not None
    ]
    by: dict[str, list[bool]] = defaultdict(list)
    for r in answers:
        by[r["condition"] or "clean"].append(bool(r["pass"]))
    entity_hits = [v for r in answers for v in r["entities"].values()]
    # The spoken text cases, clean, comparable: the same cases the text sets score.
    same = [
        r for r in answers if r.get("task") and r["condition"] == "clean" and r.get("comparable")
    ]
    ignore = [r for r in rows if r["kind"] == "ignore" and r.get("valid")]
    interrupt = [r for r in rows if r["kind"] == "interrupt" and r.get("valid")]
    paused = [r for r in ignore if r.get("clip_start_to_hold_ms") is not None]
    pauses = [ms for r in paused for ms in r.get("pause_ms", [])]
    silent = [
        r["clip_start_to_hold_ms"]
        if r.get("clip_start_to_hold_ms") is not None
        else r["clip_start_to_interrupted_ms"]
        for r in interrupt
        if r.get("clip_start_to_interrupted_ms") is not None
    ]
    sessions = [r for r in world.records if r.kind == "voice_session"]
    minutes = sum(s.seconds for s in sessions) / 60
    cost = sum(s.cost_usd for s in sessions)
    audio_in = sum(s.audio_in_bytes for s in sessions)
    audio_out = sum(s.audio_out_bytes for s in sessions)
    seconds = sum(s.seconds for s in sessions) or 1
    return {
        "answers": len(answers),
        "task_success": round(sum(r["pass"] for r in answers) / len(answers), 3)
        if answers
        else None,
        "text_cases": f"{sum(r['pass'] for r in same)}/{len(same)}",
        "text_cases_spoken_form": f"{sum(r['spoken_pass'] for r in same)}/{len(same)}",
        "task_success_spoken_form": f"{sum(r['spoken_pass'] for r in answers)}/{len(answers)}",
        "task_success_by_condition": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by.items())},
        "entity_accuracy": round(sum(entity_hits) / len(entity_hits), 3) if entity_hits else None,
        "speech_end_to_first_audio_ms": {
            "p50": pct(latency, 0.5),
            "p95": pct(latency, 0.95),
            "n": len(latency),
        },
        "false_interruptions": f"{sum(r['interrupted'] for r in ignore)}/{len(ignore)}",
        "barge_in": f"{sum(r['interrupted'] for r in interrupt)}/{len(interrupt)}",
        "clip_start_to_interrupted_ms_p50": pct(
            [
                r["clip_start_to_interrupted_ms"]
                for r in interrupt
                if r["clip_start_to_interrupted_ms"]
            ],
            0.5,
        ),
        # The agent falls silent at the hold when there is one, else at the interruption.
        "clip_start_to_silent_ms": {
            "p50": pct(silent, 0.5),
            "p95": pct(silent, 0.95),
            "n": len(silent),
        },
        # Backchannels that paused the agent without stopping it (a cost of pausing early).
        "paused_on_ignore": f"{len(paused)}/{len(ignore)}",
        "pause_ms_on_ignore": {"p50": pct(pauses, 0.5), "p95": pct(pauses, 0.95), "n": len(pauses)},
        "holds_per_paused_trial_max": max((r["holds"] for r in paused), default=0),
        "stages_ms_after_speech_end": stage_summary(answers),
        "groups": by_group(answers),
        "invalid_trials": sum(
            1 for r in rows if r["kind"] != "answer" and not r.get("valid", True)
        ),
        "errors": sum(1 for r in rows if "error" in r),
        "session_minutes": round(minutes, 2),
        "cost_usd_list_price": round(cost, 4),
        "cost_per_session_minute_usd": round(cost / minutes, 4) if minutes else None,
        # Raw PCM both ways at the browser socket; the provider socket carries it in base64.
        "browser_kbit_s": round((audio_in + audio_out) * 8 / seconds / 1000, 1),
        "provider_kbit_s_est": round((audio_in + audio_out) * 4 / 3 * 8 / seconds / 1000, 1),
        "cpu_s_per_session_minute": round(cpu_s / minutes, 2) if minutes else None,
        "process_peak_rss_mib": round(rss_kib / 1024, 1),
        "wall_s": round(wall_s, 1),
        "provider_errors": sorted({e for s in sessions for e in s.errors}),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--clips", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", default="")
    parser.add_argument("--model", default="gemini-4-live")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--parallel", type=int, default=1, help="clips at once (answer clips only)")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between sessions")
    parser.add_argument("--vad", default="", help="VoiceProfile turn settings, k=v,k=v")
    parser.add_argument("--echo-gain", type=float, default=ECHO_GAIN)
    parser.add_argument("--sites-extra", type=Path)
    parser.add_argument("--site", help="the site of clips that name none (voice_r2)")
    parser.add_argument("--suffix", default="", help="clip file suffix: -h for recordings")
    parser.add_argument("--manifest", type=Path, default=MANIFEST, help="voice_v0/v1/r2 .yaml")
    parser.add_argument("--split", choices=["dev", "held"], help="voice_v1: only this split")
    parser.add_argument("--base-clips", type=Path, help="voice_v0 clips (the long question)")
    parser.add_argument("--commerce-secrets", type=Path)
    parser.add_argument("--lane", choices=["native", "cascade"], default="native")
    parser.add_argument("--stt-key-file", type=Path, help="cascade: the challenger's key")
    parser.add_argument("--stt", choices=["groq", "deepgram"], default="groq")
    parser.add_argument("--stt-model", help="default: whisper-large-v3 (groq), nova-3 (deepgram)")
    parser.add_argument("--tts", choices=["orpheus", "inworld"], default="orpheus")
    parser.add_argument("--tts-key-file", type=Path, help="cascade: the text-to-speech key")
    parser.add_argument("--stt-language", choices=["auto", "pinned"], default="auto")
    parser.add_argument("--tts-voice", help="cascade: the speech voice (default: the adapter's)")
    parser.add_argument(
        "--words-wait", type=float, help="native words: seconds to wait for words (eval knob)"
    )
    parser.add_argument("--tts-budget", type=int, default=60, help="cascade: speech requests")
    args = parser.parse_args()

    manifest = yaml.safe_load(args.manifest.read_text(encoding="utf-8"))
    only = set(filter(None, args.only.split(",")))
    world = World(args)
    await world.start()
    clips = [c for c in manifest["clips"] if (not only or c["id"] in only)]
    clips = [{"site": args.site, "turn": "answer"} | c for c in clips]
    clips = [c for c in clips if c["site"] in world.sites]  # a WooCommerce clip needs its site
    if args.split:  # never tune on held: run it once per frozen configuration
        clips = [c for c in clips if c.get("split") == args.split]
    for human in manifest.get("human", []):  # the owner's recordings, when present
        if (args.clips / f"{human['id']}.wav").exists() and (not only or human["id"] in only):
            base = next(c for c in manifest["clips"] if c["id"] == human["of"])
            if base["site"] in world.sites:
                clips.append(
                    base | {k: v for k, v in human.items() if k != "of"} | {"source": "human"}
                )

    jobs: list[tuple[dict[str, Any], float | None]] = []
    for clip in clips:
        if clip["turn"] == "answer":
            jobs += [(clip, None)] * (args.repeats if "reply" in clip else 1)
        else:
            jobs += [(clip, OFFSETS_S[i % len(OFFSETS_S)]) for i in range(args.repeats)]

    cpu0, _ = usage_now()
    began = time.monotonic()
    gate = asyncio.Semaphore(args.parallel)
    rows: list[dict[str, Any]] = []

    async def one(clip: dict[str, Any], offset: float | None) -> None:
        async with gate:
            tts = getattr(world, "tts", None)  # the cascade lane's only
            if isinstance(tts, BudgetedTts) and tts.stopped:
                return  # the free tier's limit or the run's budget: no more clips
            try:
                if offset is None:
                    row = await answer(world, args.clips, clip, args.suffix)
                else:
                    row = await turn_taking(world, args.clips, clip, offset)
            except Exception as error:  # one failed clip is a row, not the end of the run
                row = {
                    "id": clip["id"],
                    "kind": clip["turn"],
                    "error": f"{type(error).__name__}: {error}",
                }
            row["source"] = clip.get("source", "synthetic")
            rows.append(row)
            with args.out.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(row["id"], row.get("pass"), row.get("error", ""), flush=True)
            await asyncio.sleep(args.interval)

    await asyncio.gather(*(one(c, o) for c, o in jobs))
    cpu1, rss = usage_now()
    result = summary(rows, world, time.monotonic() - began, cpu1 - cpu0, rss)
    result["model"] = args.model
    result["vad"] = world.vad
    result["echo_gain"] = args.echo_gain
    result["set"] = manifest["version"] + (f"/{args.split}" if args.split else "")
    result["set_sha256"] = hashlib.sha256(args.manifest.read_bytes()).hexdigest()[:16]
    result["parallel"] = args.parallel
    result["lane"] = args.lane
    if world.words is not None:
        sessions = [r for r in world.records if r.kind == "voice_session"]
        result["words"] = "batch side-STT (Groq Whisper, no partials): not production's figures"
        result["backchannels"] = sum(r.backchannels for r in sessions)
        result["side_stt_s"] = round(sum(r.side_stt_s for r in sessions), 1)
        result["words_wait_s"] = world.words_wait_s
    if args.lane == "cascade":
        result["lane"] = f"cascade: {args.stt} speech-to-text + {args.tts} text-to-speech"
        result["text_model"] = world.settings.model.model_id
        if isinstance(tts := getattr(world, "tts", None), BudgetedTts):
            result["tts_requests"] = tts.requests
            result["tts_stopped"] = tts.stopped
    print(json.dumps(result, ensure_ascii=False, indent=1))
    with args.out.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"summary": result}, ensure_ascii=False) + "\n")
    if world.service:
        await world.service.aclose()


if __name__ == "__main__":
    asyncio.run(main())
