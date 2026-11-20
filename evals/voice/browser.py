"""What a visitor hears, measured in a real browser on the real voice provider.

  uv run python -m evals.voice.browser --clips DIR --key-file KEY --out browser.jsonl [--repeats 3]
      [--livekit DIR]   # over WebRTC: DIR holds the LiveKit server's url, api-key, api-secret

Each trial starts the service (real realtime provider, demo shop), opens the test host page
in headless Google Chrome and turns voice on. Chrome's fake microphone plays a WAV built for
the trial: silence, a question, silence, and for a barge-in trial a second clip timed to land
while the agent answers. The widget measures in the browser, as for a real visitor, and
reports per turn (voice_client records): end of speech to first sound, and on a barge-in the
visitor's speech start to silence (provider detection + network + the browser's flush) and
the interruption signal to silence (the browser's part alone).
"""

import argparse
import json
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import uvicorn
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright

from evals.voice import audio
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.config import Settings
from vagent.main import create_app

ROOT = Path(__file__).parents[2]
RATE = 16000
ANSWERS = ["v-s01", "v-s03", "v-s04", "v-s06", "v-s09"]
BARGE = [("v-s02", "v-t09"), ("v-s02", "v-t08")]
BARGE_AFTER_S = 3.6  # after the question ends: about 1.8 s into the answer


def wav_for(clips: Path, parts: list[tuple[str | None, float]], out: Path) -> None:
    """Clips and silences in order (None = silence of the given seconds)."""
    pieces = []
    for clip, seconds in parts:
        if clip is None:
            pieces.append(audio.silence(seconds, RATE))
        else:
            signal, rate = audio.read_wav(clips / f"{clip}.wav")
            pieces.append(audio.resample(signal, rate, RATE) if rate != RATE else signal)
    audio.write_wav(out, np.concatenate(pieces).astype(np.float32), RATE)


def trial(
    key: str, wav: Path, ledger: Path, listen_s: float, livekit: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": ledger},
        model={"tools": True},
        http={"widget_dir": ROOT / "web" / "widget"},
        voice={"enabled": True, "api_key": key, "sites": ["demo-electronics"]},
        livekit=livekit or {},
    )
    app = create_app(settings, FakeTextModel())
    app.mount("/test-host", StaticFiles(directory=ROOT / "web" / "test-host"))
    app.mount("/fixture", StaticFiles(directory=ROOT / "src/vagent/fixtures/demo-electronics"))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="chrome",
                headless=True,
                args=[
                    "--use-fake-ui-for-media-stream",
                    "--use-fake-device-for-media-stream",
                    f"--use-file-for-fake-audio-capture={wav}%noloop",
                    "--autoplay-policy=no-user-gesture-required",
                ],
            )
            page = browser.new_page()
            page.goto(f"{base}/test-host/index.html?catalog=/fixture/catalog.json&api={base}")
            page.locator("agent-widget .launcher").click()
            page.locator("agent-widget .mic").click()
            page.wait_for_timeout(listen_s * 1000)
            page.locator("agent-widget .mic").click(force=True)
            page.wait_for_timeout(1500)
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
    rows = [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []
    return [r for r in rows if r["kind"] in ("voice_client", "voice_turn", "voice_session")]


def pct(values: list[float], q: float) -> float | None:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))] if ordered else None


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--clips", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--livekit", type=Path, help="folder with url, api-key, api-secret")
    args = parser.parse_args()
    key = args.key_file.read_text().strip()
    livekit = (
        {
            "url": (args.livekit / "url").read_text().strip(),
            "browser_url": (args.livekit / "url").read_text().strip(),  # same host here
            "api_key": (args.livekit / "api-key").read_text().strip(),
            "api_secret": (args.livekit / "api-secret").read_text().strip(),
            "room_prefix": "eval-",
        }
        if args.livekit
        else None
    )
    trials: list[tuple[str, list[tuple[str | None, float]], float]] = []
    for _ in range(args.repeats):
        trials += [(f"answer:{c}", [(None, 1.5), (c, 0), (None, 14)], 14) for c in ANSWERS]
        trials += [
            (f"barge:{q}+{b}", [(None, 1.5), (q, 0), (None, BARGE_AFTER_S), (b, 0), (None, 14)], 20)
            for q, b in BARGE
        ]
    client: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as work:
        for i, (name, parts, listen) in enumerate(trials):
            wav = Path(work) / f"t{i}.wav"
            wav_for(args.clips, parts, wav)
            rows = trial(key, wav, Path(work) / f"ledger{i}.jsonl", listen, livekit)
            metrics = [r for r in rows if r["kind"] == "voice_client"]
            turns = [r for r in rows if r["kind"] == "voice_turn"]
            row = {
                "trial": name,
                "metrics": [
                    {k: v for k, v in m.items() if k.endswith("_ms") or k == "echo_cancellation"}
                    for m in metrics
                ],
                "turns": [
                    {
                        "interrupted": t["interrupted"],
                        "first_audio_ms": t["last_heard_to_first_audio_ms"],
                    }
                    for t in turns
                ],
            }
            client += metrics
            with args.out.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")
            print(json.dumps(row), flush=True)
            time.sleep(2)

    def series(key: str) -> dict[str, Any]:
        values = [m[key] for m in client if m.get(key) is not None]
        return {"p50": pct(values, 0.5), "p95": pct(values, 0.95), "n": len(values)}

    result = {
        "speech_end_to_playback_ms": series("speech_end_to_playback_ms"),
        "speech_to_silence_ms": series("speech_to_silence_ms"),
        "interrupt_to_silence_ms": series("interrupt_to_silence_ms"),
    }
    print(json.dumps(result, indent=1))
    with args.out.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"summary": result}) + "\n")


if __name__ == "__main__":
    main()
