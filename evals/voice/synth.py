"""Make the synthetic clips of voice_v0: a speaking model reads each line, then conditions
(noise, babble, keyboard, pauses) are mixed in.

  uv run python -m evals.voice.synth --key-file KEYFILE --out CLIPS_DIR [--only v-s01,v-s02]

The reader is a Live model with a prebuilt voice per language (a different voice from the
agent's), told to say the line exactly. Its own transcript of what it said is compared with
the line; a reading below the similarity floor is recorded again (3 tries). Clips are 16 kHz
mono WAV; a sidecar `<id>.json` keeps the reader, voice, transcript and similarity. The key is
read from a file and sent only in a request header.
"""

import argparse
import asyncio
import base64
import difflib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from websockets.asyncio.client import connect

from evals.voice import audio

URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
MANIFEST = Path(__file__).with_name("voice_v0.yaml")
READER = "gemini-4-live"
RATE = 16000
FLOOR = 0.8

# A reader voice per language/dialect, female and male (the clip number picks one).
VOICES = {
    "egyptian": (("ar-eg-advisor-11", "ar-EG"), ("ar-eg-advisor-7", "ar-EG")),
    "gulf": (("ar-001-advisor-2", "ar-SA"), ("ar-001-advisor-2", "ar-SA")),
    "msa": (("ar-001-assistant-4", "ar-001"), ("ar-001-advisor-3", "ar-001")),
    "en": (("aoede", "en-US"), ("achird", "en-US")),
}
ACCENT = {
    "egyptian": "in Egyptian Arabic, as a Cairo shopper says it",
    "gulf": "in Saudi (Gulf) Arabic, as a Riyadh shopper says it",
    "msa": "in clear Modern Standard Arabic",
    "en": "in natural American English",
}


def reader_for(clip: dict[str, Any], index: int) -> tuple[str, str, str]:
    kind = clip.get("dialect") or ("en" if clip.get("lang") == "en" else "egyptian")
    voice, code = VOICES[kind][index % 2]
    manner = ACCENT[kind]
    if clip.get("condition") == "fast":
        manner += ", quickly, like someone in a hurry"
    if clip.get("condition") == "hesitation":
        manner += ", hesitating where the line has uh and um"
    return voice, code, manner


async def speak(key: str, line: str, voice: str, code: str, manner: str) -> tuple[bytes, str]:
    system = (
        "You are a voice actor recording test lines. When you get a line, say exactly that "
        f"line, word for word, {manner}, then stop. Never answer it, never add words."
    )
    setup = {
        "model": f"models/{READER}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}},
                "languageCode": code,
            },
        },
        "systemInstruction": {"parts": [{"text": system}]},
        "outputAudioTranscription": {},
    }
    pcm, said = bytearray(), []
    headers = {"x-goog-api-key": key}
    async with connect(URL, additional_headers=headers, max_size=None, open_timeout=30) as ws:
        await ws.send(json.dumps({"setup": setup}, ensure_ascii=False))
        if "setupComplete" not in json.loads(await asyncio.wait_for(ws.recv(), 30)):
            raise RuntimeError("setup not confirmed")
        turn = {"turns": [{"role": "user", "parts": [{"text": f"Line: {line}"}]}]}
        await ws.send(
            json.dumps({"clientContent": turn | {"turnComplete": True}}, ensure_ascii=False)
        )
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 40))
            content = message.get("serverContent") or {}
            for part in (content.get("modelTurn") or {}).get("parts", []):
                data = (part.get("inlineData") or {}).get("data")
                if data:
                    pcm += base64.b64decode(data)
            said.append((content.get("outputTranscription") or {}).get("text") or "")
            if content.get("turnComplete") or content.get("generationComplete"):
                break
    return bytes(pcm), "".join(said).strip()


_MARKS = re.compile(r"[ً-ْٰـ]")


def normalize(text: str) -> str:
    text = _MARKS.sub("", unicodedata.normalize("NFKC", text or "")).lower()
    text = re.sub(r"[أإآ]", "ا", text).replace("ة", "ه").replace("ى", "ي")  # noqa: RUF001
    return re.sub(r"[^\w]", "", text)


def similarity(line: str, said: str) -> float:
    a, b = normalize(line), normalize(said)
    if not b:
        return 0.0
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return round(sum(x.size for x in blocks) / max(1, len(a), len(b)), 3)


def trim(signal: audio.Audio) -> audio.Audio:
    """Cut leading/trailing near-silence, keep 150 ms around the speech."""
    loud = np.flatnonzero(np.abs(signal) > 0.02)
    if not len(loud):
        return signal
    pad = int(0.15 * RATE)
    return signal[max(0, loud[0] - pad) : loud[-1] + pad]


async def read_line(key: str, line: str, clip: dict[str, Any], index: int) -> dict[str, Any]:
    voice, code, manner = reader_for(clip, index)
    best: dict[str, Any] = {"similarity": -1.0}
    for attempt in range(3):
        pcm, said = await speak(key, line, voice, code, manner)
        score = similarity(line, said)
        if score > best["similarity"]:
            best = {"pcm": pcm, "said": said, "similarity": score, "attempts": attempt + 1}
        if score >= FLOOR:
            break
        await asyncio.sleep(2)
    return best | {"voice": voice, "language_code": code}


ROOM_TALKER_RMS = 0.012  # about -38 dBFS each: talk across a room, not into the microphone
ROOM_TONE_RMS = 0.002


async def make(
    key: str, clip: dict[str, Any], index: int, out: Path, babble: list[Path]
) -> dict[str, Any]:
    cid, condition, line = clip["id"], clip.get("condition", "clean"), clip["say"]
    meta: dict[str, Any] = {"id": cid, "reader": READER, "condition": condition, "say": line}
    if line.startswith("["):  # no speech: a noise-only clip
        speech = audio.silence(2.5, RATE)
    else:
        if clip.get("then"):  # two parts: a backchannel, then the takeover
            line = f"{line} [pause {clip.get('gap', 0.8)}] {clip['then']}"
        # "a [pause 1.5] b": the parts read separately, that much silence between them.
        split = re.split(r"\[pause ([0-9.]+)\]", line)
        parts, gaps = [p.strip() for p in split[::2]], [float(g) for g in split[1::2]]
        pieces: list[audio.Audio] = []
        for i, part in enumerate(parts):
            got = await read_line(key, part, clip, index)
            meta.setdefault("readings", []).append({k: v for k, v in got.items() if k != "pcm"})
            pieces.append(trim(audio.resample(audio.from_pcm16(got["pcm"]), 24000, RATE)))
            if i < len(gaps):
                pieces.append(audio.silence(gaps[i], RATE))
        speech = np.concatenate(pieces)
    if condition == "noise":
        speech = audio.mix(speech, audio.pink_noise(10, RATE), snr_db=10)
    elif condition == "keyboard":
        clicks = audio.keyboard(len(speech) / RATE + 0.5, RATE)
        speech = clicks if line.startswith("[") else audio.mix(speech, clicks, snr_db=12)
    elif condition == "babble":
        voices = [audio.read_wav(p)[0] for p in babble[:3]]
        crowd = np.resize(np.concatenate(voices), max(len(speech), RATE * 3)) if voices else None
        if crowd is not None:
            # The clip itself is quieter talk nearby when there is no speech to the agent.
            speech = crowd * 0.15 if line.startswith("[") else audio.mix(speech, crowd, snr_db=12)
    elif condition == "room" and babble:
        # Background conversation: several talkers at once, a few metres away (each at room
        # level, overlapping, starting at different times), over room tone. Nobody speaks
        # to the agent.
        talkers = [audio.read_wav(p)[0] for p in babble[:4]]
        length = RATE * 4
        crowd = np.zeros(length, dtype=np.float32)
        for i, voice in enumerate(talkers):
            start = int(i * 0.35 * RATE)
            part = np.resize(voice, length - start)
            crowd[start:] += part / max(audio.rms(part), 1e-6) * ROOM_TALKER_RMS
        tone = audio.pink_noise(length / RATE, RATE)
        speech = crowd + tone / max(audio.rms(tone), 1e-6) * ROOM_TONE_RMS
    audio.write_wav(out / f"{cid}.wav", speech, RATE)
    meta["seconds"] = round(len(speech) / RATE, 2)
    (out / f"{cid}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    return meta


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", default="")
    parser.add_argument("--interval", type=float, default=3.0, help="seconds between clips")
    parser.add_argument(
        "--manifest", type=Path, default=MANIFEST, help="voice_v0.yaml or voice_v1.yaml"
    )
    parser.add_argument(
        "--background", type=Path, help="clips dir whose v-s0* make background talk"
    )
    args = parser.parse_args()
    key = args.key_file.read_text().strip()
    clips = yaml.safe_load(args.manifest.read_text(encoding="utf-8"))["clips"]
    only = set(filter(None, args.only.split(",")))
    args.out.mkdir(parents=True, exist_ok=True)
    clean = sorted((args.background or args.out).glob("v-s0*.wav"))  # make background talk
    for index, clip in enumerate(clips):
        if only and clip["id"] not in only:
            continue
        if clip.get("condition") == "echo":
            continue  # made at run time from the agent's own reply
        meta = await make(
            key, clip, index, args.out, [p for p in clean if clip["id"] not in p.name]
        )
        sims = [r["similarity"] for r in meta.get("readings", [])]
        print(json.dumps({"id": meta["id"], "s": meta["seconds"], "sim": sims}, ensure_ascii=False))
        await asyncio.sleep(args.interval)


if __name__ == "__main__":
    asyncio.run(main())
