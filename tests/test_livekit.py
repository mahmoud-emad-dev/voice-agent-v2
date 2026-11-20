"""Voice over a self-hosted LiveKit room (adapters/inbound/http/livekit.py): who may get a
room, what the browser's token allows, and how the agent's side of the room behaves. The
room itself is faked here; a live server is exercised by the voice evals."""

import asyncio
import base64
import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import Visitor
from tests.fake_voice import FakeVoice
from vagent.adapters.inbound.http import livekit
from vagent.adapters.inbound.http.livekit import RoomClient, access_token
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.config import Settings
from vagent.main import create_app

KEY, SECRET = "lk-test-key", "lk-test-secret-0123456789abcdef"


def claims_of(token: str) -> dict[str, Any]:
    head, body, signature = token.split(".")
    expected = hmac.new(SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(signature + "==") == expected  # signed with the secret
    claims: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=="))
    return claims


def test_a_browser_token_joins_one_room_and_publishes_only_its_microphone() -> None:
    claims = claims_of(access_token(KEY, SECRET, identity="v-1", room="stg-abc", ttl_s=60))
    assert claims["iss"] == KEY and claims["sub"] == "v-1"
    assert 55 <= claims["exp"] - time.time() <= 61
    assert claims["video"] == {
        "room": "stg-abc",
        "roomJoin": True,
        "canPublish": True,
        "canSubscribe": True,
        "canPublishData": True,
        "canPublishSources": ["microphone"],
    }  # no roomCreate, roomList, roomAdmin or roomRecord


@pytest.fixture
def make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    hosted: list[tuple[str, str]] = []

    async def host(room: str, visitor: str, found: Any, state: Any) -> None:
        hosted.append((room, visitor))
        await asyncio.sleep(3600)  # a room waiting for its visitor

    monkeypatch.setattr(livekit, "host_room", host)
    contexts: list[Any] = []

    def make(
        *, sites: list[str], livekit_on: bool = True, max_connections: int = 4, extra: str = ""
    ) -> Any:
        site_file = tmp_path / f"sites-{len(contexts)}.toml"
        site_file.write_text(extra, encoding="utf-8")
        settings = Settings(
            _env_file=None,
            sites={"extra_file": site_file},
            observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
            voice={
                "enabled": True,
                "api_key": "voice-key-0123456789",
                "sites": sites,
                "max_connections": max_connections,
            },
            livekit=(
                {
                    "url": "ws://10.0.0.1:7880",
                    "browser_url": "ws://127.0.0.1:7880",
                    "api_key": KEY,
                    "api_secret": SECRET,
                    "room_prefix": "stg-",
                }
                if livekit_on
                else {}
            ),
        )
        context = TestClient(create_app(settings, FakeTextModel()))
        client = context.__enter__()
        contexts.append(context)
        client.app.state.voice_port = FakeVoice()  # type: ignore[attr-defined]
        client.hosted = hosted  # type: ignore[attr-defined]
        return client

    yield make
    for context in contexts:
        context.__exit__(None, None, None)


def test_a_room_is_made_for_an_admitted_visitor_and_the_agent_joins_it(make_client: Any) -> None:
    client = make_client(sites=["demo-electronics"])
    answer = Visitor(client, "demo-electronics").post("/api/v1/voice/livekit", json={})
    assert answer.status_code == 200, answer.text
    room = answer.json()
    assert room["url"] == "ws://127.0.0.1:7880"  # the browser's address, not the API's
    assert room["room"].startswith("stg-") and len(room["room"]) > 20  # opaque
    claims = claims_of(room["token"])
    assert claims["video"]["room"] == room["room"] and claims["sub"].startswith("v-")
    # The agent's task starts on the server's loop after the answer is sent: give it a moment.
    deadline = time.monotonic() + 2
    while not client.hosted and time.monotonic() < deadline:
        time.sleep(0.01)
    assert client.hosted == [(room["room"], claims["sub"])]  # the agent hosts that room


def test_rooms_are_refused_where_voice_is_not_offered(make_client: Any) -> None:
    off = make_client(sites=["woo-test"])
    answer = Visitor(off, "demo-electronics").post("/api/v1/voice/livekit", json={})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (404, "voice_unavailable")
    no_livekit = make_client(sites=["demo-electronics"], livekit_on=False)
    answer = Visitor(no_livekit, "demo-electronics").post("/api/v1/voice/livekit", json={})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (503, "voice_off")
    assert off.hosted == []


def test_bootstrap_tells_the_widget_which_transport_voice_uses(make_client: Any) -> None:
    def transport(client: Any) -> str:
        issued = client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-electronics"})
        return str(issued.json()["voice_transport"])

    assert transport(make_client(sites=["demo-electronics"])) == "livekit"
    assert transport(make_client(sites=["demo-electronics"], livekit_on=False)) == "socket"


def test_livekit_stays_off_until_the_browser_has_its_own_address() -> None:
    # The API's address may be private: it is never handed to a browser as a fallback.
    api_only = {"url": "ws://10.0.0.1:7880", "api_key": KEY, "api_secret": SECRET}
    assert not Settings(_env_file=None, livekit=api_only).livekit.ready
    both = api_only | {"browser_url": "wss://voice.example"}
    assert Settings(_env_file=None, livekit=both).livekit.ready


def test_rooms_waiting_for_their_visitor_count_against_the_cap(make_client: Any) -> None:
    client = make_client(sites=["demo-electronics"], max_connections=1)
    visitor = Visitor(client, "demo-electronics")
    assert visitor.post("/api/v1/voice/livekit", json={}).status_code == 200
    busy = visitor.post("/api/v1/voice/livekit", json={})
    assert (busy.status_code, busy.json()["detail"]["code"]) == (503, "voice_busy")


SHOP = """
[shop-x]
tenant_id = "shop-x"
name = "Shop X"
kind = "online shop"
country = "EG"
currency = "EGP"
primary_language = "ar"
tone = "brief"
capabilities = ["help"]
allowed_origins = ["https://shop-x.example"]

[shop-x.voice]
voice = "Kore"
"""


def test_a_shop_site_gets_rooms_only_from_its_own_pages(make_client: Any) -> None:
    client = make_client(sites=["shop-x"], extra=SHOP)
    own = {"Origin": "https://shop-x.example"}
    token = client.post("/api/v1/widget/bootstrap", json={"site_id": "shop-x"}, headers=own)
    auth = {"Authorization": f"Bearer {token.json()['token']}"}
    elsewhere = client.post(
        "/api/v1/voice/livekit", json={}, headers=auth | {"Origin": "https://evil.example"}
    )
    assert (elsewhere.status_code, elsewhere.json()["detail"]["code"]) == (
        403,
        "origin_not_allowed",
    )
    assert client.post("/api/v1/voice/livekit", json={}, headers=auth | own).status_code == 200


class FakeRoom:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.sent: list[dict[str, Any]] = []
        self.local_participant = SimpleNamespace(send_text=self._send)

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler

    async def _send(self, text: str, **_: Any) -> None:
        self.sent.append(json.loads(text))


class FakeSource:
    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.cleared = 0
        self.queued_duration = 0.0  # seconds of captured audio LiveKit has not sent yet

    async def capture_frame(self, frame: Any) -> None:
        self.frames.append(bytes(frame.data))
        await asyncio.sleep(0)

    def clear_queue(self) -> None:
        self.cleared += 1


def packet(identity: str, message: dict[str, Any], topic: str = "vagent") -> Any:
    who = SimpleNamespace(identity=identity)
    return SimpleNamespace(participant=who, topic=topic, data=json.dumps(message).encode())


@pytest.mark.anyio
async def test_the_agent_hears_only_the_visitor_the_room_was_made_for() -> None:
    room = FakeRoom()
    client = RoomClient(room, "v-me")  # type: ignore[arg-type]
    room.handlers["data_received"](packet("v-other", {"type": "start"}))
    room.handlers["data_received"](packet("v-me", {"type": "start"}, topic="chat"))
    assert not client.started.done()
    room.handlers["data_received"](packet("v-me", {"type": "start", "page": None}))
    room.handlers["data_received"](packet("v-me", {"type": "start"}))  # a resent start
    room.handlers["data_received"](packet("v-me", {"type": "mic_pause"}))
    room.handlers["participant_disconnected"](SimpleNamespace(identity="v-other"))
    room.handlers["participant_disconnected"](SimpleNamespace(identity="v-me"))
    assert client.started.result() == {"type": "start", "page": None}
    # Control messages reach the session; the visitor leaving ends it at once.
    assert [item async for item in client.inbound()] == [{"type": "mic_pause"}]


@pytest.mark.anyio
async def test_hold_stops_the_agents_voice_and_an_interruption_drops_the_rest() -> None:
    room, source = FakeRoom(), FakeSource()
    client = RoomClient(room, "v-me")  # type: ignore[arg-type]
    client._source = source  # type: ignore[assignment]
    player = asyncio.create_task(client._play(1000))  # 20 ms frames of 40 bytes
    await client.audio(b"\x01\x00" * 100)  # 10 frames
    await asyncio.sleep(0.01)
    await client.message("hold")
    held = len(source.frames)
    await client.audio(b"\x01\x00" * 100)
    await asyncio.sleep(0.05)
    assert len(source.frames) == held and source.cleared == 1  # silent while held
    await client.message("release")
    await asyncio.sleep(0.01)
    assert len(source.frames) > held
    await client.message("interrupted")
    await asyncio.sleep(0.01)
    assert not client._pending and source.cleared == 2  # the rest is never played
    assert [m["type"] for m in room.sent] == ["hold", "release", "interrupted"]
    player.cancel()
    await client.close()
