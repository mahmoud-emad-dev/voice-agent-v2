"""Time a text-to-speech voice on the fixed TTS script and keep its audio for listening.

  uv run python -m evals.voice.tts_bench --tts inworld|orpheus --key-file KEY --out DIR
      [--voice V] [--language ar-SA] [--script evals/voice/tts_script.yaml] [--repeats 3]
      [--only t-sa01,t-en01] [--price-per-m-chars 10] [--gap-s 0]

Each script line is spoken `--repeats` times through the TTSPort exactly as the cascade
calls it: `speak(text, TtsVoice(voice, language))`, the line's `text` being what the cascade
would send (its spoken form). The language is the line's locale, or `--language` for every
line (a site pinned to one language speaks its English replies with that setting too).

Per call the row keeps: the time to the first audio chunk (`first_audio_ms`, what a visitor
waits for after the reply's text is ready), to the last chunk (`total_ms`), the seconds of
audio, and the real-time factor `rtf` = total time / audio time (under 1: speech arrives
faster than it plays). A failed call keeps its error kind and nothing else. The first repeat
of each line is saved as 16-bit mono WAV at the port's rate for the listening page.

Output: DIR/<tts>-<voice>/{<id>.wav, rows.jsonl, summary.json}. The summary gives p50/p95
first audio and RTF over all calls and per language, the failures, the characters sent and
their list-price cost (`--price-per-m-chars`, US$ per million characters; no price, no cost).

Orpheus (Groq) is the free challenger, eval only: `--gap-s` paces calls under its rate limit;
the wait is outside the timed window.
"""

import argparse
import asyncio
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any

import yaml

from vagent.adapters.outbound.speech.groq import GroqOrpheusTts, wav
from vagent.adapters.outbound.speech.inworld import InworldTts
from vagent.application.ports import ModelError
from vagent.application.speech import TTSPort, TtsVoice

CALL_TIMEOUT_S = 60.0  # a whole line; the adapters bound the wait for each chunk themselves


async def speak_line(tts: TTSPort, text: str, voice: TtsVoice) -> tuple[dict[str, Any], bytes]:
    """One timed call: its measurements and the audio it returned."""
    chunks: list[bytes] = []
    first_ms: float | None = None
    started = time.monotonic()
    try:
        async with asyncio.timeout(CALL_TIMEOUT_S):
            async for pcm in tts.speak(text, voice):
                if first_ms is None:
                    first_ms = (time.monotonic() - started) * 1000
                chunks.append(pcm)
    except ModelError as error:
        return {"error": error.kind, "detail": error.detail[:200]}, b""
    except TimeoutError:
        return {"error": "timeout", "detail": f"no end within {CALL_TIMEOUT_S:.0f} s"}, b""
    total_ms = (time.monotonic() - started) * 1000
    pcm = b"".join(chunks)
    audio_s = len(pcm) / (2 * tts.rate)
    return {
        "first_audio_ms": round(first_ms, 1) if first_ms is not None else None,
        "total_ms": round(total_ms, 1),
        "audio_s": round(audio_s, 3),
        "rtf": round(total_ms / 1000 / audio_s, 3) if audio_s else None,
        "error": None if pcm else "empty",
    }, pcm


async def bench(
    tts: TTSPort,
    lines: list[dict[str, Any]],
    *,
    voice: str | None,
    language: str | None,
    repeats: int,
    gap_s: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """Speak every line `repeats` times: the rows, and each line's first-repeat audio."""
    rows: list[dict[str, Any]] = []
    audio: dict[str, bytes] = {}
    for line in lines:
        for repeat in range(repeats):
            if rows and gap_s:
                await asyncio.sleep(gap_s)
            tts_voice = TtsVoice(voice=voice, language=language or line["locale"])
            measured, pcm = await speak_line(tts, line["text"], tts_voice)
            if repeat == 0 and pcm:
                audio[line["id"]] = pcm
            row = {
                "id": line["id"],
                "lang": line["lang"],
                "dialect": line.get("dialect"),
                "language": tts_voice.language,
                "repeat": repeat,
                "chars": len(line["text"]),
                "first_audio_ms": None,
                "total_ms": None,
                "audio_s": None,
                "rtf": None,
            }
            rows.append(row | measured)
            print(json.dumps({k: row[k] for k in ("id", "repeat")} | measured), flush=True)
    return rows, audio


def write_run(
    out: Path, rows: list[dict[str, Any]], audio: dict[str, bytes], rate: int, summary: Any
) -> None:
    """out/<id>.wav (16-bit mono at the port's rate), rows.jsonl and summary.json."""
    out.mkdir(parents=True, exist_ok=True)
    for line_id, pcm in audio.items():
        (out / f"{line_id}.wav").write_bytes(wav(pcm, rate))
    (out / "rows.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def _pct(values: list[float], q: int) -> float | None:
    """The q-th percentile (nearest rank), or None without values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if not r["error"]]
    first = [r["first_audio_ms"] for r in ok if r["first_audio_ms"] is not None]
    rtf = [r["rtf"] for r in ok if r["rtf"] is not None]
    return {
        "calls": len(rows),
        "failures": len(rows) - len(ok),
        "first_audio_ms_p50": _pct(first, 50),
        "first_audio_ms_p95": _pct(first, 95),
        "rtf_p50": round(statistics.median(rtf), 3) if rtf else None,
        "rtf_p95": _pct(rtf, 95),
    }


def summarize(
    rows: list[dict[str, Any]], *, tts: str, model: str, voice: str, price_per_m: float | None
) -> dict[str, Any]:
    # Every call is billed for its text, failed ones too (the provider metered it).
    chars = sum(r["chars"] for r in rows)
    return {
        "tts": tts,
        "model": model,
        "voice": voice,
        **_stats(rows),
        "errors": sorted({r["error"] for r in rows if r["error"]}),
        "by_lang": {lang: _stats([r for r in rows if r["lang"] == lang]) for lang in ("ar", "en")},
        "chars_sent": chars,
        "price_per_m_chars": price_per_m,
        "cost_usd": round(chars * price_per_m / 1e6, 4) if price_per_m is not None else None,
    }


def make_tts(name: str, key: str, model: str | None) -> TTSPort:
    """The adapter the cascade (inworld) or the voice evals (orpheus) use, on its own model
    unless one is named."""
    if name == "inworld":
        return InworldTts(api_key=key, model=model) if model else InworldTts(api_key=key)
    return GroqOrpheusTts(api_key=key, model=model) if model else GroqOrpheusTts(api_key=key)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tts", choices=["inworld", "orpheus"], required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--model", help="the provider's model id (default: the adapter's)")
    parser.add_argument("--voice", help="the provider's voice id (default: the adapter's)")
    parser.add_argument("--language", help="BCP-47 for every line (default: each line's)")
    parser.add_argument("--script", type=Path, default=Path("evals/voice/tts_script.yaml"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--only", help="comma-separated line ids")
    parser.add_argument("--price-per-m-chars", type=float, help="list price, US$ per 1M chars")
    parser.add_argument("--gap-s", type=float, help="pause between calls (orpheus: 6.5)")
    args = parser.parse_args()

    lines = yaml.safe_load(args.script.read_text(encoding="utf-8"))["lines"]
    if args.only:
        wanted = set(args.only.split(","))
        lines = [line for line in lines if line["id"] in wanted]
    tts = make_tts(args.tts, args.key_file.read_text().strip(), args.model)
    voice_label = args.voice or "default"
    out = args.out / f"{args.tts}-{voice_label}"
    gap_s = args.gap_s if args.gap_s is not None else (6.5 if args.tts == "orpheus" else 0.0)
    rows, audio = asyncio.run(
        bench(
            tts, lines, voice=args.voice, language=args.language, repeats=args.repeats, gap_s=gap_s
        )
    )
    summary = summarize(
        rows, tts=args.tts, model=tts.model, voice=voice_label, price_per_m=args.price_per_m_chars
    )
    write_run(out, rows, audio, tts.rate, summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
