"""The cascade lane's speech-to-text and text turn on the voice clips, scored like text.

  uv run python -m evals.voice.cascade --clips DIR --stt-key-file KEY --out run.jsonl
      [--stt groq|deepgram] [--manifest evals/voice/voice_v0.yaml] [--only v-s01,v-s03]
      [--stt-model whisper-large-v3] [--language pinned|multi] [--keyterms on|off]
      [--turn --model-key-file KEY]

Groq (batch Whisper, the default): each answer clip is sent at once in 100 ms frames into the
STT adapter (its own endpointing and requests, as in the cascade). Deepgram (streaming): the
clip is fed like a microphone, 20 ms frames at real-time pace, then silence until its final
arrives, so the partials and their timing are the ones a visitor would see. Either way the
transcript is the one the cascade would hear. The row scores it against the clip's line
(word and character error rates, entities) and times the STT: from the end of the clip's
audio to its last final (`stt_end_to_final_ms`).

A streaming row also keeps every partial and final with its arrival time (ms from the
clip's first audio), the first partial's time (`first_partial_ms`), and `revisions`: how many
times a transcript rewrote words already shown. Within one utterance, each partial (and the
final that closes it) should only add words after the ones shown before; one that changes
or drops any of them counts once. 0 means the words on screen never changed, only grew.

With `--turn` the transcript then goes through the same text path as the text sets
(evals/promptfoo_provider: TurnService, the configured model, tools, the frozen checker), so
task success compares with text and native voice on the same cases. Text-to-speech is not
part of this run.

`--language pinned` gives the STT the site's voice language (ar-SA, ar-EG; English clips
too, as a pinned site would), `multi` (or its older name `auto`) lets it detect. Keyterms
come from the site's catalog (application/speech.catalog_keyterms), as the cascade sends
them.
"""

import argparse
import asyncio
import json
import os
import re
import statistics
import time
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from evals.promptfoo_provider import call_api
from evals.tools.checks import score
from evals.voice.run import case_of, entities, load_clip, spoken_digits
from evals.voice.synth import normalize
from vagent.adapters.outbound.speech.deepgram import DeepgramStt
from vagent.adapters.outbound.speech.groq import GroqWhisperStt
from vagent.application.cascade import Sentences
from vagent.application.speech import (
    Final,
    SttConfig,
    STTPort,
    SttStream,
    catalog_keyterms,
    keyterms_version,
)
from vagent.bootstrap import load_catalogs, load_sites

FRAME = 1600  # 100 ms of 16 kHz audio
TAIL_S = 1.0  # silence after the clip, so the endpointing can finish the utterance
LIVE_FRAME = 320  # 20 ms: a streaming STT is fed like a microphone
LIVE_TAIL_S = 5.0  # at most this much silence after the clip while its final is awaited


async def transcribe(stt: STTPort, config: SttConfig, signal: np.ndarray) -> tuple[str, float, int]:
    """The clip's transcript, the time from the end of its audio to the last final, and the
    number of STT requests (utterances) it took."""
    pcm = (np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes() + b"\0\0" * int(16000 * TAIL_S)
    stream = await stt.open(config)
    finals: list[str] = []
    reader = asyncio.create_task(_collect(stream, finals))
    for i in range(0, len(pcm), 2 * FRAME):
        await stream.send_audio(pcm[i : i + 2 * FRAME])
    await stream.end()
    ended = time.monotonic()
    await stream.close()
    await reader
    return " ".join(finals), time.monotonic() - ended, len(finals)


async def _collect(stream: Any, finals: list[str]) -> None:
    async for event in stream.events():
        finals.append(event.text)


async def stream_live(stt: STTPort, config: SttConfig, signal: np.ndarray) -> dict[str, Any]:
    """Feed the clip at real-time pace, then silence until the utterance in progress is
    final (or LIVE_TAIL_S passes). Times are ms from the first audio frame."""
    pcm = (np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes()
    stream = await stt.open(config)
    heard: list[dict[str, Any]] = []  # every event: final or not, text, arrival ms
    t0 = time.monotonic()
    reader = asyncio.create_task(_record(stream, heard, t0))
    frame, silence = 2 * LIVE_FRAME, bytes(2 * LIVE_FRAME)
    speech_end = len(pcm) / (2 * stream.rate)
    sent = 0
    try:
        while not reader.done():
            elapsed = sent / (2 * stream.rate)
            last = heard[-1] if heard else None
            if last and last["final"] and last["ms"] >= speech_end * 1000:
                break  # the clip is over, its last words are final, nothing is in progress
            if elapsed >= speech_end + LIVE_TAIL_S:
                break
            await asyncio.sleep(max(0.0, t0 + elapsed - time.monotonic()))
            await stream.send_audio(pcm[sent : sent + frame] if sent < len(pcm) else silence)
            sent += frame
        if reader.done():
            reader.result()  # a provider error ends the clip with it
    finally:
        await stream.close()
        reader.cancel()
    finals = [e for e in heard if e["final"]]
    partials = [e for e in heard if not e["final"]]
    end_ms = speech_end * 1000
    return {
        "heard": " ".join(e["text"] for e in finals),
        "end_to_final_s": (finals[-1]["ms"] - end_ms) / 1000 if finals else None,
        "finals": finals,
        "partials": partials,
        "first_partial_ms": partials[0]["ms"] if partials else None,
        "revisions": revisions(heard),
    }


async def _record(stream: SttStream, heard: list[dict[str, Any]], t0: float) -> None:
    async for event in stream.events():
        ms = round((time.monotonic() - t0) * 1000)
        heard.append({"final": isinstance(event, Final), "text": event.text, "ms": ms})


def revisions(heard: list[dict[str, Any]]) -> int:
    """How many times a transcript changed or dropped words already shown in its utterance
    (adding words after them is not a revision); see the module docstring."""
    count = 0
    shown: list[str] = []
    for event in heard:
        words = event["text"].split()
        if words[: len(shown)] != shown:
            count += 1
        shown = [] if event["final"] else words
    return count


def error_rate(reference: list[str], hypothesis: list[str]) -> float:
    """Edit distance over the reference length (word or character error rate)."""
    if not reference:
        return 0.0 if not hypothesis else 1.0
    row = list(range(len(hypothesis) + 1))
    for i, ref in enumerate(reference, 1):
        prev, row[0] = row[0], i
        for j, hyp in enumerate(hypothesis, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ref != hyp))
    return row[-1] / len(reference)


def tokens(text: str) -> list[str]:
    """Words for the error rates: normalized one by one, stage directions ("[pause 1.5]",
    "[noise]") left out."""
    words = re.sub(r"\[[^\]]*\]", " ", text).split()
    return [w for w in map(normalize, words) if w]


async def clip_row(
    args: argparse.Namespace, stt: STTPort, sites: Any, catalogs: Any, clip: dict[str, Any]
) -> dict[str, Any]:
    site = sites[clip["site"]]
    language = (site.voice.language_code if site.voice else None) or "multi"
    catalog = catalogs.get(clip["site"])
    terms = catalog_keyterms(catalog.catalog) if catalog and args.keyterms == "on" else ()
    config = SttConfig(language=language if args.language == "pinned" else "multi", keyterms=terms)
    live: dict[str, Any] = {}
    if args.transcripts:  # the transcript of an earlier run: no STT request
        heard, stt_s, utterances = args.transcripts[clip["id"]], 0.0, 0
    elif args.stt == "deepgram":
        live = await stream_live(stt, config, load_clip(args.clips, clip["id"]))
        heard, stt_s = live.pop("heard"), live.pop("end_to_final_s")
        utterances = len(live["finals"])
    else:
        heard, stt_s, utterances = await transcribe(stt, config, load_clip(args.clips, clip["id"]))
    said = tokens(clip["say"])
    row: dict[str, Any] = {
        "id": clip["id"],
        "site": clip["site"],
        "task": clip.get("task"),
        "lang": clip.get("lang"),
        "dialect": clip.get("dialect"),
        "condition": clip.get("condition"),
        "say": clip["say"],
        "heard": heard,
        "wer": round(error_rate(said, tokens(heard)), 3),
        "cer": round(error_rate(list("".join(said)), list("".join(tokens(heard)))), 3),
        "entities": entities(clip.get("entities", []), heard, []),
        "stt_end_to_final_ms": None if stt_s is None else round(stt_s * 1000),
        "stt_requests": utterances,
        "stt_language": config.language,
        "keyterms": len(terms),
        "keyterms_version": keyterms_version(terms),
        **live,
    }
    if not args.turn or "task" not in clip:
        return row
    case = case_of(clip)
    message = heard or "…"
    timing: dict[str, float | None] = {}
    reply = Sentences(timing)  # as the cascade speaks it: sentence by sentence
    started = time.monotonic()
    vars_ = case | {"message": message, "site_id": clip["site"]}
    options: dict[str, Any] = {"emit": reply.feed}
    if args.spoken:  # the cascade's voice rules, as its turns are answered
        options["spoken_by"] = "eval-voice"
    out = await call_api(message, options, {"vars": vars_})
    done = time.monotonic()
    meta = out.get("metadata") or {}
    calls = meta.get("tool_calls") or []
    reply = out.get("output", "")
    row |= {
        "reply": reply,
        "tools": [(c["name"], c["status"], c.get("args")) for c in calls],
        "turn_ms": meta.get("turn_ms"),
        "first_text_ms": _ms(started, timing.get("first_text")),
        "first_sentence_ms": _ms(started, timing.get("first_sentence")),
        "whole_reply_ms": _ms(started, done),
        "text_model": meta.get("model_id"),
        "turn_cost_usd": meta.get("cost_usd"),
        "comparable": "page_context" not in case,
    }
    row["entities"] = entities(clip.get("entities", []), heard, calls)
    if out.get("error"):
        return row | {"pass": False, "reasons": [out["error"]], "spoken_pass": False}
    events = meta.get("events")
    spoken = score(spoken_digits(reply), calls, case.get("expect", {}), events)
    return (
        row | score(reply, calls, case.get("expect", {}), events) | {"spoken_pass": spoken["pass"]}
    )


def _ms(start: float, end: float | None) -> float | None:
    return None if end is None else round((end - start) * 1000)


def summary(rows: list[dict[str, Any]], args: argparse.Namespace) -> dict[str, Any]:
    ents = [ok for r in rows for ok in r["entities"].values()]
    clean = [r for r in rows if r.get("condition") == "clean" and r.get("task")]
    scored = [r for r in clean if "pass" in r and r.get("comparable", True)]
    ms = sorted(r["stt_end_to_final_ms"] for r in rows if r["stt_end_to_final_ms"] is not None)
    turn = sorted(r["turn_ms"] for r in rows if r.get("turn_ms") is not None)

    def spread(key: str) -> dict[str, Any]:
        values = sorted(r[key] for r in rows if r.get(key) is not None)
        return {"p50": pct(values, 0.5), "p95": pct(values, 0.95), "n": len(values)}

    def pct(values: list[float], q: float) -> float | None:
        return values[min(len(values) - 1, int(len(values) * q))] if values else None

    return {
        "lane": "cascade (Deepgram streaming; no TTS)"
        if args.stt == "deepgram"
        else "cascade (challenger: Groq free, batch Whisper + own endpointing; no TTS)",
        "clips": len(rows),
        "wer_mean": round(statistics.mean(r["wer"] for r in rows), 3) if rows else None,
        "cer_mean": round(statistics.mean(r["cer"] for r in rows), 3) if rows else None,
        "wer_by_lang": {
            lang: round(statistics.mean(r["wer"] for r in rows if r["lang"] == lang), 3)
            for lang in sorted({r["lang"] for r in rows if r["lang"]})
        },
        "entity_accuracy": round(sum(ents) / len(ents), 3) if ents else None,
        "task_success_clean": f"{sum(r['pass'] for r in scored)}/{len(scored)}" if scored else None,
        "task_success_clean_spoken_form": f"{sum(r['spoken_pass'] for r in scored)}/{len(scored)}"
        if scored
        else None,
        "all_answers": f"{sum(r.get('pass', False) for r in rows)}/{len(rows)}",
        "stt_end_to_final_ms": {"p50": pct(ms, 0.5), "p95": pct(ms, 0.95), "n": len(ms)},
        "turn_ms": {"p50": pct(turn, 0.5), "p95": pct(turn, 0.95), "n": len(turn)},
        "first_text_ms": spread("first_text_ms"),
        "first_sentence_ms": spread("first_sentence_ms"),
        "whole_reply_ms": spread("whole_reply_ms"),
        "first_partial_ms": spread("first_partial_ms"),
        "revisions": spread("revisions"),
        "text_model": next((r["text_model"] for r in rows if r.get("text_model")), None),
        "stt_requests": sum(r["stt_requests"] for r in rows),
        "stt": args.stt,
        "stt_model": args.stt_model,
        "language_mode": args.language,
        "keyterms": args.keyterms,
        "voice_rules": args.spoken,
        "set": f"{args.manifest.name}",
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", type=Path, required=True)
    parser.add_argument("--stt-key-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("voice_v0.yaml"))
    parser.add_argument("--only", default="")
    parser.add_argument("--stt", choices=["groq", "deepgram"], default="groq")
    parser.add_argument("--stt-model", help="default: whisper-large-v3-turbo, or nova-3")
    parser.add_argument("--language", choices=["pinned", "multi", "auto"], default="pinned")
    parser.add_argument("--keyterms", choices=["on", "off"], default="on")
    parser.add_argument("--turn", action="store_true", help="also run the text turn and score it")
    parser.add_argument("--spoken", action="store_true", help="--turn under the voice rules")
    parser.add_argument("--transcripts", type=Path, help="reuse the transcripts of a run's jsonl")
    parser.add_argument("--model-key-file", type=Path, help="the text model's key (with --turn)")
    parser.add_argument("--interval", type=float, default=3.5, help="seconds between clips")
    args = parser.parse_args()
    if args.model_key_file:  # the text model comes from VAGENT_MODEL__*, its key from a file
        os.environ["VAGENT_MODEL__API_KEY"] = args.model_key_file.read_text().strip()
    if args.transcripts:
        lines = args.transcripts.read_text(encoding="utf-8").splitlines()
        args.transcripts = {r["id"]: r["heard"] for r in map(json.loads, filter(None, lines))}
    key = args.stt_key_file.read_text().strip()
    stt: STTPort
    if args.stt == "deepgram":
        args.stt_model = args.stt_model or "nova-3"
        stt = DeepgramStt(api_key=key, model=args.stt_model)
    else:
        args.stt_model = args.stt_model or "whisper-large-v3-turbo"
        stt = GroqWhisperStt(api_key=key, model=args.stt_model)
    sites = load_sites()
    catalogs = load_catalogs(sites)
    only = set(filter(None, args.only.split(",")))
    clips = [
        c
        for c in yaml.safe_load(args.manifest.read_text(encoding="utf-8"))["clips"]
        if c.get("turn") == "answer" and (not only or c["id"] in only)
    ]
    rows = []
    with args.out.open("w", encoding="utf-8") as out:
        for clip in clips:
            row = await clip_row(args, stt, sites, catalogs, clip)
            rows.append(row)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(row["id"], row["wer"], row.get("pass"), row["heard"][:60], flush=True)
            if any("rate_limited" in str(r) for r in row.get("reasons", [])):
                print("stopped: the provider's rate limit (free tier)", flush=True)
                break  # never retry into a limit: the run is rerun later, paced
            await asyncio.sleep(args.interval)  # the free tier's requests per minute
    print(json.dumps(summary(rows, args), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
