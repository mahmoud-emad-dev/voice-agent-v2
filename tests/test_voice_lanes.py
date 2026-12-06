"""Voice lanes over the one voice socket: a site's profile names its lane and a fallback, and
each session starts on the first one this deployment can run (adapters/inbound/http/voice.py)."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import Visitor
from tests.fake_speech import FakeStt, FakeTts
from tests.fake_voice import FakeVoice
from vagent.adapters.inbound.http.voice import voice_lane
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ModelError
from vagent.config import Settings
from vagent.main import create_app

SITE = """
[talk]
tenant_id = "talk"
name = "Talk"
kind = "online shop"
country = "EG"
currency = "EGP"
primary_language = "ar"
tone = "brief"
capabilities = ["help"]

[talk.voice]
language_code = "ar-EG"
lane = "cascade"
{fallback}
"""


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[Any]:
    clients: list[Any] = []

    def make(fallback: str = "", *, speech: bool = True, native: bool = True) -> Any:
        extra = tmp_path / f"sites-{len(clients)}.toml"
        extra.write_text(SITE.format(fallback=fallback), encoding="utf-8")
        settings = Settings(
            _env_file=None,
            observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
            voice={"enabled": True, "api_key": "voice-key-0123456789", "sites": ["talk"]},
            sites={"extra_file": extra},
        )
        context = TestClient(create_app(settings, FakeTextModel()))
        client = context.__enter__()
        clients.append(context)
        state = client.app.state  # type: ignore[attr-defined]
        state.voice_port = FakeVoice() if native else None
        state.stt_port, state.tts_port = (FakeStt(), FakeTts()) if speech else (None, None)
        return client

    yield make
    for context in clients:
        context.__exit__(None, None, None)


def until(found: Any, timeout: float = 5) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := found()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return value


def start(client: TestClient, ws: Any) -> dict[str, Any]:
    visitor = Visitor(client, "talk")
    answer = visitor.post("/api/v1/voice/tickets", json={})
    assert answer.status_code == 200, answer.text
    ws.send_text(json.dumps({"type": "start", "ticket": answer.json()["ticket"]}))
    return dict(json.loads(ws.receive_text()))


def test_a_cascade_site_answers_a_spoken_turn_through_the_socket(make_client: Any) -> None:
    client = make_client()
    stt: FakeStt = client.app.state.stt_port
    tts: FakeTts = client.app.state.tts_port
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ready = start(client, ws)
        assert ready["type"] == "ready" and ready["output_rate"] == tts.rate
        ws.send_bytes(b"\x01\x00" * 1600)
        stream = until(lambda: stt.streams and stt.streams[-1])
        assert stream.config.language == "ar-EG"  # the profile's language, pinned
        until(lambda: stream.audio)
        portal = client.portal
        assert portal is not None
        portal.call(stream.say, "عندكم سماعات؟")
        frames: list[Any] = []
        while not any(isinstance(f, dict) and f.get("type") == "turn_done" for f in frames):
            frame = ws.receive()
            frames.append(frame.get("bytes") or json.loads(frame["text"]))
        ws.send_text(json.dumps({"type": "stop"}))
    messages = [f for f in frames if isinstance(f, dict)]
    # The utterance went through the typed turn (the fake model echoes it) and was spoken.
    assert {"type": "heard", "text": "عندكم سماعات؟"} in messages
    said = next(m["text"] for m in messages if m["type"] == "said")
    assert said == "[fake] عندكم سماعات؟" and tts.spoken
    assert any(isinstance(f, bytes) for f in frames)


def test_without_speech_providers_a_cascade_site_falls_back_to_native(make_client: Any) -> None:
    client = make_client('fallback_lane = "native"', speech=False)
    port: FakeVoice = client.app.state.voice_port
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ready = start(client, ws)
        ws.send_bytes(b"\x01\x00" * 1600)
        until(lambda: port.connections)  # the native provider was opened
        ws.send_text(json.dumps({"type": "stop"}))
    assert ready["type"] == "ready"


def test_a_lane_whose_provider_is_down_gives_way_to_the_fallback(make_client: Any) -> None:
    client = make_client('fallback_lane = "native"')
    port: FakeVoice = client.app.state.voice_port
    client.app.state.stt_port = FakeStt(refuse=ModelError("unavailable", "down"))
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        messages = [start(client, ws)]
        while messages[-1]["type"] != "closed":
            messages.append(json.loads(ws.receive_text()))
    assert messages[-1]["reason"] == "provider_error" and not port.connections
    # The visitor presses again: the other lane serves, and the button never went away.
    bootstrap = client.post("/api/v1/widget/bootstrap", json={"site_id": "talk"})
    assert bootstrap.json()["voice"] is True
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        assert start(client, ws)["type"] == "ready"
        until(lambda: port.connections)
        ws.send_text(json.dumps({"type": "stop"}))
    client.app.state.voice_lane_rests["cascade"] = 0.0  # a minute later
    assert voice_lane(client.app.state.sites["talk"], client.app.state) == "cascade"


def test_a_site_whose_lanes_cannot_start_offers_no_voice(make_client: Any) -> None:
    client = make_client(speech=False)  # cascade only, and no speech providers here
    bootstrap = client.post("/api/v1/widget/bootstrap", json={"site_id": "talk"})
    assert bootstrap.json()["voice"] is False  # no microphone button
    answer = Visitor(client, "talk").post("/api/v1/voice/tickets", json={})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (503, "voice_off")


def test_voice_is_a_labelled_beta_and_only_on_sites_that_ask_for_it(make_client: Any) -> None:
    """Public defaults to text (D-089): a site without a voice profile offers no voice even
    on a deployment where voice is on, and the server refuses its tickets."""
    client = make_client()
    talk = client.post("/api/v1/widget/bootstrap", json={"site_id": "talk"}).json()
    assert talk["voice"] is True and talk["voice_beta"] is True  # the mic says "Beta"
    assert talk["voice_language"] == "ar-EG"  # the live caption's language
    quiet = client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-perfume"}).json()
    assert quiet["voice"] is False and quiet["voice_beta"] is False
    assert quiet["voice_language"] is None
    answer = Visitor(client, "demo-perfume").post("/api/v1/voice/tickets", json={})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (404, "voice_unavailable")
