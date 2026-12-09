"""The voice WebSocket: who may open it, and what crosses it.

A ticket comes from an authenticated HTTP call and is bound to that visitor's tenant, site
and session; the socket accepts it once, and only from the site's own origins when the site
lists them. The provider is the fake one (tests/fake_voice.py).
"""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.conftest import Visitor
from tests.fake_voice import FakeVoice
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.realtime import AudioOut, InputText, OutputText, TurnDone
from vagent.config import Settings
from vagent.main import create_app

KEY = "voice-key-0123456789-abcdef"
SHOP = "https://shop.example"
SITES = f"""
[shop-x]
tenant_id = "shop-x"
name = "Shop X"
kind = "online shop"
country = "EG"
currency = "EGP"
primary_language = "ar"
tone = "brief"
capabilities = ["help"]
allowed_origins = ["{SHOP}"]

[shop-x.voice]
voice = "Kore"
"""


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[tuple[TestClient, FakeVoice]]:
    extra = tmp_path / "sites.toml"
    extra.write_text(SITES, encoding="utf-8")
    settings = Settings(
        _env_file=None,
        model={"tools": True},
        observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
        voice={"enabled": True, "api_key": KEY, "sites": ["demo-electronics", "shop-x"]},
        sites={"extra_file": extra},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        port = client.app.state.voice_port = FakeVoice()  # type: ignore[attr-defined]
        yield client, port


def ticket(visitor: Visitor, session_id: str | None = None) -> str:
    body = {"session_id": session_id} if session_id else {}
    answer = visitor.post("/api/v1/voice/tickets", json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["path"] == "/api/v1/voice/ws"
    return str(answer.json()["ticket"])


def first(ws: Any) -> dict[str, Any]:
    return dict(json.loads(ws.receive_text()))


def wait(port: FakeVoice, timeout: float = 5) -> Any:
    deadline = time.monotonic() + timeout
    while not port.connections:
        assert time.monotonic() < deadline, "no provider connection"
        time.sleep(0.02)
    return port.connections[-1]


def test_a_spoken_exchange_crosses_the_socket(app_client: tuple[TestClient, FakeVoice]) -> None:
    client, port = app_client
    visitor = Visitor(client, "demo-electronics")
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": ticket(visitor)}))
        ready = first(ws)
        assert ready["type"] == "ready" and ready["input_rate"] == 16000
        ws.send_bytes(b"\x01\x00" * 1600)  # 100 ms of microphone audio
        conn = wait(port)
        portal = client.portal
        assert portal is not None  # inside the client context
        portal.call(
            conn.emit,
            InputText("hello"),
            AudioOut(b"\x02\x00" * 10),
            OutputText("Hi!"),
            TurnDone(),
        )
        frames: list[Any] = []
        while not any(isinstance(f, dict) and f.get("type") == "turn_done" for f in frames):
            frame = ws.receive()
            frames.append(frame.get("bytes") or json.loads(frame["text"]))
        ws.send_text(json.dumps({"type": "stop"}))
        closed = first(ws)
    assert conn.audio == [b"\x01\x00" * 1600]
    assert b"\x02\x00" * 10 in frames
    assert closed == {"type": "closed", "reason": "visitor"}
    # The provider key never reaches the browser.
    assert KEY not in json.dumps([f for f in frames if isinstance(f, dict)] + [ready])


def test_the_browsers_playback_report_reaches_the_records(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    """What the visitor heard (timings, a choppy reply, its network route, a live caption) is
    kept per turn; a report that is not one is dropped."""
    client, _ = app_client
    visitor = Visitor(client, "demo-electronics")
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": ticket(visitor)}))
        assert first(ws)["type"] == "ready"
        report = {
            "type": "metric",
            "turn_id": "t1",
            "speech_end_to_playback_ms": 1400,
            "concealed_ms": 380,
            "concealment_events": 12,
            "route": "tcp/relay",
            "jitter_buffer_ms": 240,
            "live_caption": True,
        }
        ws.send_text(json.dumps(report))
        ws.send_text(json.dumps(report | {"turn_id": "t2", "concealed_ms": -5}))
        ws.send_text(json.dumps(report | {"turn_id": "t3", "route": "<script>"}))
        ws.send_text(json.dumps({"type": "stop"}))
        first(ws)
    ledger = client.app.state.settings.observability.turn_ledger_path  # type: ignore[attr-defined]
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    reports = [r for r in rows if r["kind"] == "voice_client"]
    assert len(reports) == 1
    assert reports[0]["concealed_ms"] == 380 and reports[0]["concealment_events"] == 12
    assert reports[0]["live_caption"] is True
    assert (reports[0]["route"], reports[0]["jitter_buffer_ms"]) == ("tcp/relay", 240)


def test_a_ping_is_answered_while_the_conversation_runs(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    """The browser's liveness check: a dead link closes nothing, so it asks."""
    client, _ = app_client
    visitor = Visitor(client, "demo-electronics")
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": ticket(visitor)}))
        assert first(ws)["type"] == "ready"
        ws.send_text(json.dumps({"type": "ping"}))
        kinds = [first(ws)["type"]]
        while kinds[-1] != "pong":  # a greeting may come first
            kinds.append(first(ws)["type"])
        ws.send_text(json.dumps({"type": "stop"}))


def test_tickets_need_a_visitor_and_a_voice_site(app_client: tuple[TestClient, FakeVoice]) -> None:
    client, _ = app_client
    offered = {
        site: client.post("/api/v1/widget/bootstrap", json={"site_id": site}).json()["voice"]
        for site in ("demo-electronics", "demo-perfume")
    }
    assert offered == {"demo-electronics": True, "demo-perfume": False}  # the widget's mic
    assert client.post("/api/v1/voice/tickets", json={}).status_code == 401
    perfume = Visitor(client, "demo-perfume")  # a site without a voice profile
    answer = perfume.post("/api/v1/voice/tickets", json={})
    assert (answer.status_code, answer.json()["detail"]["code"]) == (404, "voice_unavailable")


@pytest.mark.parametrize("forged", ["not-a-real-ticket-0000", None])
def test_a_forged_or_reused_ticket_opens_nothing(
    app_client: tuple[TestClient, FakeVoice], forged: str | None
) -> None:
    client, port = app_client
    visitor = Visitor(client, "demo-electronics")
    good = ticket(visitor)
    if forged is None:  # used once already
        with client.websocket_connect("/api/v1/voice/ws") as ws:
            ws.send_text(json.dumps({"type": "start", "ticket": good}))
            assert first(ws)["type"] == "ready"
            ws.send_text(json.dumps({"type": "stop"}))
        port.connections.clear()
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": forged or good}))
        assert first(ws) == {"type": "error", "code": "invalid_ticket", "retryable": False}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert port.connections == []


def test_another_visitors_conversation_cannot_be_opened(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    client, port = app_client
    owner, other = Visitor(client, "demo-electronics"), Visitor(client, "demo-electronics")
    turn = owner.post("/api/v1/turns", json={"message": "hi"})
    session_id = turn.json()["session_id"]
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": ticket(other, session_id)}))
        assert first(ws)["code"] == "unknown_session"
    assert port.connections == []


def test_a_shop_site_takes_voice_only_from_its_own_pages(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    client, port = app_client
    shop = client.post(
        "/api/v1/widget/bootstrap", json={"site_id": "shop-x"}, headers={"Origin": SHOP}
    )
    headers = {"Authorization": f"Bearer {shop.json()['token']}"}
    for origin, expected in (("https://evil.example", "error"), (SHOP, "ready")):
        issued = client.post("/api/v1/voice/tickets", json={}, headers=headers).json()["ticket"]
        with client.websocket_connect("/api/v1/voice/ws", headers={"Origin": origin}) as ws:
            ws.send_text(json.dumps({"type": "start", "ticket": issued}))
            answer = first(ws)
            assert answer["type"] == expected, answer
            if expected == "ready":
                ws.send_text(json.dumps({"type": "stop"}))
    assert len(port.connections) == 1


def test_a_start_that_is_not_a_start_is_refused(app_client: tuple[TestClient, FakeVoice]) -> None:
    client, _ = app_client
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": "x" * 20, "site_id": "other"}))
        assert first(ws)["code"] == "bad_start"


def test_at_the_cap_a_reconnecting_browser_gets_in_and_a_new_one_waits(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    client, _ = app_client
    state = client.app.state  # type: ignore[attr-defined]
    state.settings = state.settings.model_copy(
        update={"voice": state.settings.voice.model_copy(update={"max_connections": 1})}
    )
    owner, other = Visitor(client, "demo-electronics"), Visitor(client, "demo-electronics")
    with client.websocket_connect("/api/v1/voice/ws") as first_ws:
        first_ws.send_text(json.dumps({"type": "start", "ticket": ticket(owner)}))
        session_id = first(first_ws)["session_id"]
        with client.websocket_connect("/api/v1/voice/ws") as again:
            again.send_text(json.dumps({"type": "start", "ticket": ticket(owner, session_id)}))
            assert first(again)["type"] == "ready"
            assert first(first_ws) == {"type": "closed", "reason": "superseded"}
            with client.websocket_connect("/api/v1/voice/ws") as new:
                new.send_text(json.dumps({"type": "start", "ticket": ticket(other)}))
                assert first(new) == {"type": "error", "code": "voice_busy", "retryable": True}
            again.send_text(json.dumps({"type": "stop"}))


def test_a_visitor_has_one_voice_connection_a_new_one_replaces_it(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    """Even on a new conversation (a second tab), one visitor holds one connection."""
    client, _ = app_client
    visitor = Visitor(client, "demo-electronics")
    with client.websocket_connect("/api/v1/voice/ws") as first_ws:
        first_ws.send_text(json.dumps({"type": "start", "ticket": ticket(visitor)}))
        earlier = first(first_ws)["session_id"]
        with client.websocket_connect("/api/v1/voice/ws") as second:
            second.send_text(json.dumps({"type": "start", "ticket": ticket(visitor)}))
            assert first(second)["session_id"] != earlier
            assert first(first_ws) == {"type": "closed", "reason": "superseded"}
            second.send_text(json.dumps({"type": "stop"}))


def test_a_reconnect_over_a_link_the_server_never_saw_close_starts_from_the_whole_talk(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    """A phone changed network: its old connection is still open here, a turn half done. The
    new connection replaces it, and the model behind the new one hears that turn too."""
    client, port = app_client
    visitor = Visitor(client, "demo-electronics")
    portal = client.portal
    assert portal is not None
    with client.websocket_connect("/api/v1/voice/ws") as old:
        old.send_text(json.dumps({"type": "start", "ticket": ticket(visitor)}))
        session_id = first(old)["session_id"]
        old.send_bytes(b"\x01\x00" * 1600)
        conn = wait(port)
        portal.call(conn.emit, InputText("which watch is cheapest?"), OutputText("The cheapest"))
        while first(old).get("type") != "said":  # the turn is under way here
            pass
        with client.websocket_connect("/api/v1/voice/ws") as new:
            new.send_text(json.dumps({"type": "start", "ticket": ticket(visitor, session_id)}))
            assert first(new)["session_id"] == session_id
            history = [m.content for m in port.connections[-1].setup.history]
            new.send_text(json.dumps({"type": "stop"}))
    assert any("which watch is cheapest?" in text for text in history), history


def test_a_site_with_a_voice_profile_offers_none_unless_the_deployment_names_it(
    tmp_path: Path,
) -> None:
    """Voice is an opt-in beta (D-089): enabled, but named only for another site, the demo
    store shows no microphone and its tickets are refused."""
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
        voice={"enabled": True, "api_key": KEY, "sites": ["woo-test"]},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        client.app.state.voice_port = FakeVoice()  # type: ignore[attr-defined]
        bootstrap = client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-electronics"})
        assert bootstrap.json()["voice"] is False
        answer = Visitor(client, "demo-electronics").post("/api/v1/voice/tickets", json={})
        assert (answer.status_code, answer.json()["detail"]["code"]) == (404, "voice_unavailable")


def test_voice_speaks_the_chosen_language_and_follows_the_page(
    app_client: tuple[TestClient, FakeVoice],
) -> None:
    """A visitor who chose English gets English speech; a page the widget moves to during
    voice becomes the session's page (the next spoken turn plans its commands on it)."""
    client, port = app_client
    visitor = Visitor(client, "demo-electronics")
    home = {"view": "home", "route": "/", "lang": "en"}
    cart = {"view": "cart", "route": "/cart/", "lang": "en"}
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": ticket(visitor), "page": home}))
        ready = first(ws)
        conn = wait(port)
        ws.send_text(json.dumps({"type": "page", "page": cart}))
        ws.send_text(json.dumps({"type": "page", "page": {"view": "<nonsense>"}}))  # dropped
        ws.send_text(json.dumps({"type": "stop"}))
        first(ws)
    assert conn.setup.profile.language_code == "en-US"  # the site's own is ar-SA
    store = client.app.state.turn_service._sessions  # type: ignore[attr-defined]
    session, _ = store._sessions[ready["session_id"]]
    assert session.page.view == "cart" and session.page.route == "/cart/"


@pytest.mark.parametrize("demo", [True, False])
def test_a_connection_chooses_its_execution_mode_only_on_a_demonstration(
    app_client: tuple[TestClient, FakeVoice], demo: bool
) -> None:
    client, port = app_client
    settings = client.app.state.settings  # type: ignore[attr-defined]
    chosen = settings.execution.model_copy(update={"demo": demo})
    client.app.state.settings = settings.model_copy(  # type: ignore[attr-defined]
        update={"execution": chosen}
    )
    body = {"site_id": "demo-electronics"}
    offered = client.post("/api/v1/widget/bootstrap", json=body).json()["voice_mode"]
    assert offered == ("direct" if demo else None)  # no mode control for real visitors
    visitor = Visitor(client, "demo-electronics")
    with client.websocket_connect("/api/v1/voice/ws") as ws:
        ws.send_text(json.dumps({"type": "start", "ticket": ticket(visitor), "mode": "hybrid"}))
        ready = first(ws)
    assert ready.get("execution") == ({"mode": "hybrid", "reason": "mode:hybrid"} if demo else None)
    delegates = "delegate" in {t.name for t in wait(port).setup.tools}
    assert delegates is demo


def test_voice_greets_first_on_a_new_conversation_only(tmp_path: Path) -> None:
    extra = tmp_path / "sites.toml"
    extra.write_text(
        SITES + '\n[shop-x.greeting]\nar = "أهلاً بك في شوب إكس!"\nen = "Welcome to Shop X!"\n',
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        model={"tools": True},
        observability={"turn_ledger_path": tmp_path / "turns.jsonl"},
        voice={"enabled": True, "api_key": KEY, "sites": ["shop-x"]},
        sites={"extra_file": extra},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        port = client.app.state.voice_port = FakeVoice()  # type: ignore[attr-defined]
        shop = client.post(
            "/api/v1/widget/bootstrap", json={"site_id": "shop-x"}, headers={"Origin": SHOP}
        )
        headers = {"Authorization": f"Bearer {shop.json()['token']}"}
        issued = client.post("/api/v1/voice/tickets", json={}, headers=headers).json()["ticket"]
        with client.websocket_connect("/api/v1/voice/ws", headers={"Origin": SHOP}) as ws:
            ws.send_text(json.dumps({"type": "start", "ticket": issued}))
            assert first(ws)["type"] == "ready"
            assert first(ws)["type"] == "greeting"  # the widget shows it as its welcome card
            conn = wait(port)
            deadline = time.monotonic() + 3
            while not conn.notes and time.monotonic() < deadline:
                time.sleep(0.02)
            ws.send_text(json.dumps({"type": "stop"}))
    [note] = conn.notes
    assert "أهلاً بك في شوب إكس!" in note and "switched on the microphone" in note
