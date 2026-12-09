"""The widget's application socket and the client-turn ledger: who may open the socket, that
a turn over it is the same turn as over SSE, and that a message sent twice (a retry, the
other transport) is never run twice."""

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.conftest import Visitor
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ToolCall
from vagent.config import Settings
from vagent.main import create_app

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
"""


@pytest.fixture
def app(tmp_path: Path) -> Iterator[tuple[TestClient, FakeTextModel]]:
    extra = tmp_path / "sites.toml"
    extra.write_text(SITES, encoding="utf-8")
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        sites={"extra_file": extra},
    )
    model = FakeTextModel()
    with TestClient(create_app(settings, model)) as client:
        yield client, model


def ticket(visitor: Visitor) -> str:
    answer = visitor.post("/api/v1/widget/tickets", json={})
    assert answer.status_code == 200, answer.text
    assert answer.json()["path"] == "/api/v1/widget/ws"
    return str(answer.json()["ticket"])


def frames(ws: Any, until: str) -> list[dict[str, Any]]:
    seen = []
    while True:
        frame = json.loads(ws.receive_text())
        seen.append(frame)
        if frame["type"] in (until, "error", "rejected", "closed", "pong"):
            return seen


def hello(client: TestClient, sock: Any, visitor: Visitor) -> dict[str, Any]:
    sock.send_text(json.dumps({"type": "hello", "v": 1, "ticket": ticket(visitor)}))
    return dict(json.loads(sock.receive_text()))


def test_a_turn_over_the_socket_is_the_same_turn_as_over_sse(
    app: tuple[TestClient, FakeTextModel],
) -> None:
    client, model = app
    visitor = Visitor(client, "demo-perfume")
    with client.websocket_connect("/api/v1/widget/ws") as sock:
        ready = hello(client, sock, visitor)
        assert ready["type"] == "ready" and ready["heartbeat_s"] > 0
        sock.send_text(json.dumps({"type": "ping", "t": 7}))
        assert json.loads(sock.receive_text()) == {"type": "pong", "t": 7}
        sock.send_text(json.dumps({"type": "turn", "id": "c-turn-0001", "message": "عايز برفان"}))
        got = frames(sock, "assistant_done")
    kinds = [f["type"] for f in got]
    assert kinds[0] == "accepted" and kinds[1] == "turn_started" and kinds[-1] == "assistant_done"
    assert "assistant_text_delta" in kinds
    # Every turn frame names the client's id, numbered in order.
    turn = got[1:]
    assert {f["id"] for f in turn} == {"c-turn-0001"}
    assert [f["n"] for f in turn] == list(range(len(turn)))
    assert got[-1]["result"]["reply"] == "[fake] عايز برفان"
    assert len(model.calls) == 1


def test_a_message_sent_again_is_answered_from_the_ledger_not_run_twice(
    app: tuple[TestClient, FakeTextModel],
) -> None:
    client, model = app
    visitor = Visitor(client, "demo-perfume")
    with client.websocket_connect("/api/v1/widget/ws") as sock:
        hello(client, sock, visitor)
        sock.send_text(json.dumps({"type": "turn", "id": "c-turn-0002", "message": "hi"}))
        done = frames(sock, "assistant_done")[-1]
    # The socket dropped after the reply; the widget falls back to SSE with the same id.
    again = visitor.post(
        "/api/v1/turns/stream", json={"message": "hi", "client_turn_id": "c-turn-0002"}
    )
    events = [json.loads(line[6:]) for line in again.text.splitlines() if line.startswith("data: ")]
    assert [e["type"] for e in events] == ["turn_started", "assistant_done"]
    assert events[-1]["result"]["turn_id"] == done["result"]["turn_id"]
    status = client.get("/api/v1/turns/by-client/c-turn-0002", headers=visitor.headers).json()
    assert status["state"] == "done" and status["result"]["reply"] == "[fake] hi"
    assert len(model.calls) == 1  # one model call for one message
    # Another visitor cannot read it.
    other = Visitor(client, "demo-perfume")
    assert client.get("/api/v1/turns/by-client/c-turn-0002", headers=other.headers).json() == {
        "state": "unknown",
        "turn_id": None,
        "session_id": None,
        "result": None,
    }


def test_a_failed_turn_is_forgotten_so_it_may_be_sent_again(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, observability={"turn_ledger_path": tmp_path / "t.jsonl"})
    with TestClient(create_app(settings, FakeTextModel(fail_with="timeout"))) as client:
        visitor = Visitor(client, "demo-perfume")
        body = {"message": "hi", "client_turn_id": "c-turn-0003"}
        failed = visitor.post("/api/v1/turns/stream", json=body)
        assert '"code":"model_timeout"' in failed.text
        status = client.get("/api/v1/turns/by-client/c-turn-0003", headers=visitor.headers)
        assert status.json()["state"] == "unknown"


def test_who_may_open_the_socket(app: tuple[TestClient, FakeTextModel]) -> None:
    client, _ = app
    # No visitor token, no ticket.
    assert client.post("/api/v1/widget/tickets", json={}).status_code == 401
    visitor = Visitor(client, "demo-perfume")
    issued = ticket(visitor)
    for hello, code in (
        ({"type": "hello", "v": 1, "ticket": "forged-ticket-0000000"}, "invalid_ticket"),
        ({"type": "start", "ticket": issued}, "bad_hello"),
    ):
        with client.websocket_connect("/api/v1/widget/ws") as ws:
            ws.send_text(json.dumps(hello))
            assert json.loads(ws.receive_text()) == {"type": "closed", "code": code}
    # Single use: the first redeems it, the second is refused.
    for expected in ("ready", "closed"):
        with client.websocket_connect("/api/v1/widget/ws") as ws:
            ws.send_text(json.dumps({"type": "hello", "v": 1, "ticket": issued}))
            assert json.loads(ws.receive_text())["type"] == expected
    # A shop site takes it only from its own pages.
    shop = client.post(
        "/api/v1/widget/bootstrap", json={"site_id": "shop-x"}, headers={"Origin": SHOP}
    )
    headers = {"Authorization": f"Bearer {shop.json()['token']}", "Origin": SHOP}
    for origin, expected in (("https://evil.example", "closed"), (SHOP, "ready")):
        issued = client.post("/api/v1/widget/tickets", json={}, headers=headers).json()["ticket"]
        with client.websocket_connect("/api/v1/widget/ws", headers={"Origin": origin}) as ws:
            ws.send_text(json.dumps({"type": "hello", "v": 1, "ticket": issued}))
            assert json.loads(ws.receive_text())["type"] == expected


def test_bad_frames_get_an_error_and_enough_of_them_close_the_socket(
    app: tuple[TestClient, FakeTextModel],
) -> None:
    client, model = app
    visitor = Visitor(client, "demo-perfume")
    with client.websocket_connect("/api/v1/widget/ws") as sock:
        hello(client, sock, visitor)
        sock.send_text("{not json")
        assert json.loads(sock.receive_text())["code"] == "bad_frame"
        sock.send_text(json.dumps({"type": "teleport"}))
        assert json.loads(sock.receive_text())["code"] == "unknown_type"
        sock.send_text(json.dumps({"type": "turn", "id": "x", "message": "hi"}))  # id too short
        assert json.loads(sock.receive_text())["code"] == "bad_frame"
        sock.send_bytes(b"\x00\x01")
        assert json.loads(sock.receive_text())["code"] == "binary_not_allowed"
        sock.send_text("x" * (64 * 1024 + 1))
        assert json.loads(sock.receive_text())["code"] == "too_large"
        with pytest.raises(WebSocketDisconnect):  # the fifth bad frame: closed
            sock.receive_text()
    assert model.calls == []


class HeldModel(FakeTextModel):
    """Answers only when released: a turn that is still running."""

    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()
        self.entered = threading.Event()

    async def generate(self, *args: Any, **kwargs: Any) -> Any:
        self.entered.set()
        await asyncio.to_thread(self.release.wait, 10)
        return await super().generate(*args, **kwargs)


def test_a_message_still_running_is_not_run_again_and_cancel_frees_it(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, observability={"turn_ledger_path": tmp_path / "t.jsonl"})
    model = HeldModel()
    with TestClient(create_app(settings, model)) as client:
        visitor = Visitor(client, "demo-perfume")
        turn = {"type": "turn", "id": "c-turn-0004", "message": "hi"}
        with client.websocket_connect("/api/v1/widget/ws") as first:
            hello(client, first, visitor)
            first.send_text(json.dumps(turn))
            assert json.loads(first.receive_text())["type"] == "accepted"
            assert model.entered.wait(5)
            # A second tab (or the SSE fallback) sends the same message meanwhile.
            body = {"message": "hi", "client_turn_id": "c-turn-0004"}
            again = visitor.post("/api/v1/turns/stream", json=body)
            assert '"code":"turn_in_progress"' in again.text and '"retryable":true' in again.text
            with client.websocket_connect("/api/v1/widget/ws") as second:
                hello(client, second, visitor)
                second.send_text(json.dumps(turn))
                got = frames(second, "error")
                assert got[0] == {"type": "accepted", "id": "c-turn-0004", "replayed": True}
                assert got[-1]["code"] == "turn_in_progress"
            status = client.get("/api/v1/turns/by-client/c-turn-0004", headers=visitor.headers)
            assert status.json()["state"] == "running"
            first.send_text(json.dumps({"type": "cancel", "id": "c-turn-0004"}))
            for _ in range(100):  # the cancelled turn leaves the ledger
                status = client.get("/api/v1/turns/by-client/c-turn-0004", headers=visitor.headers)
                if status.json()["state"] == "unknown":
                    break
                time.sleep(0.02)
            assert status.json()["state"] == "unknown"
            # Nothing of the reply arrives from the cancelled turn; the socket still answers.
            first.send_text(json.dumps({"type": "ping", "t": 1}))
            late = frames(first, "pong")
            assert late[-1] == {"type": "pong", "t": 1}
            assert {f["type"] for f in late[:-1]} <= {"turn_started"}
        model.release.set()
        # Cancelled means not stored: the same message may now be sent and is answered once.
        done = visitor.post("/api/v1/turns/stream", json=body)
        assert '"type":"assistant_done"' in done.text
    assert len(model.calls) == 1


def test_a_tool_turn_crosses_the_socket_with_its_page_commands(tmp_path: Path) -> None:
    search = ToolCall("c1", "search_products", {"category": "smartwatches", "sort": "price_asc"})
    model = FakeTextModel(scripts=[[[search], "Samsung Galaxy Watch (46 mm) is 718 SAR."]])
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        model={"tools": True},
    )
    with TestClient(create_app(settings, model)) as client:
        visitor = Visitor(client, "demo-electronics")
        with client.websocket_connect("/api/v1/widget/ws") as sock:
            hello(client, sock, visitor)
            sock.send_text(
                json.dumps({"type": "turn", "id": "c-turn-0005", "message": "cheapest?"})
            )
            got = frames(sock, "assistant_done")
            # The socket stays usable for the next message.
            sock.send_text(json.dumps({"type": "ping", "t": 2}))
            assert json.loads(sock.receive_text()) == {"type": "pong", "t": 2}
    kinds = [f["type"] for f in got]
    assert kinds[:5] == ["accepted", "turn_started", "tool_started", "tool_finished", "ui_commands"]
    ui = [f for f in got if f["type"] == "ui_commands"]
    assert [u["seq"] for u in ui] == [0, 1]  # the batches' own order survives the envelope
    assert [f["n"] for f in got[1:]] == list(range(len(got) - 1))
    assert got[-1]["result"]["reply"].startswith("Samsung")


def test_bootstrap_hands_the_widget_its_site_greeting_and_who_is_returning(
    tmp_path: Path,
) -> None:
    extra = tmp_path / "sites.toml"
    extra.write_text(
        SITES
        + """
[shop-x.greeting]
ar = "أهلاً! أقدر أساعدك تلاقي اللي محتاجه."
returning_ar = "أهلاً بيك تاني!"
suggestions_ar = ["عندكم سماعات؟"]
nudge_after_s = 8
events = ["added_to_cart"]

[shop-x.theme]
accent = "#ff5917"
font = "DM Sans, system-ui, sans-serif"
side = "left"
""",
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        sites={"extra_file": extra},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        first = client.post(
            "/api/v1/widget/bootstrap", json={"site_id": "shop-x"}, headers={"Origin": SHOP}
        ).json()
        again = client.post(
            "/api/v1/widget/bootstrap",
            json={"site_id": "shop-x", "token": first["token"]},
            headers={"Origin": SHOP},
        ).json()
        plain = client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-perfume"}).json()
    assert first["returning"] is False and again["returning"] is True
    greeting = first["greeting"]
    assert greeting["returning_ar"] == "أهلاً بيك تاني!" and greeting["en"] is None
    assert greeting["on_open"] is True and greeting["nudge_after_s"] == 8
    assert greeting["events"] == ["added_to_cart"]
    assert greeting["suggestions_ar"] == ["عندكم سماعات؟"] and greeting["suggestions_en"] == []
    assert plain["greeting"] is None
    theme = first["theme"]
    assert theme["accent"] == "#ff5917" and theme["side"] == "left" and theme["text"] is None
    assert plain["theme"] is None


def test_bootstrap_hands_the_widget_its_names_views_and_checkout(tmp_path: Path) -> None:
    extra = tmp_path / "sites.toml"
    extra.write_text(
        SITES + 'name_ar = "متجر إكس"\nname_en = "X Store"\nviews = ["closed", "standard"]\n'
        'checkout = "host"\n',
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        sites={"extra_file": extra},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        got = client.post(
            "/api/v1/widget/bootstrap", json={"site_id": "shop-x"}, headers={"Origin": SHOP}
        ).json()
        plain = client.post("/api/v1/widget/bootstrap", json={"site_id": "demo-perfume"}).json()
    assert (got["site_name_ar"], got["site_name_en"]) == ("متجر إكس", "X Store")
    assert got["views"] == ["closed", "standard"] and got["checkout"] == "host"
    assert plain["site_name_en"] is None and len(plain["views"]) == 5  # the default: all five
    assert plain["checkout"] == "guided"


@pytest.mark.parametrize(
    "views", [["standard"], ["closed", "compact"], ["closed", "standard", "standard"]]
)
def test_the_launcher_and_panel_views_are_always_listed(views: list[str]) -> None:
    from pydantic import ValidationError

    from vagent.domain.sites import Site

    fields = {"site_id": "s", "tenant_id": "s", "name": "S", "kind": "shop", "country": "EG",
              "currency": "EGP", "primary_language": "ar", "tone": "brief",
              "capabilities": ["help"]}  # fmt: skip
    with pytest.raises(ValidationError):
        Site.model_validate({**fields, "views": views})


@pytest.mark.parametrize(
    "bad",
    [
        {"nudge_after_s": 1},
        {"events": ["Bad Event"]},
        {"ar": "x" * 401},
        {"nudge_en": "x" * 121},
        {"sound": True},
        {"suggestions_en": ["a", "b", "c"]},
        {"suggestions_ar": ["x" * 49]},
    ],
)
def test_a_greeting_is_short_plain_text_with_approved_events_only(bad: dict[str, Any]) -> None:
    from pydantic import ValidationError

    from vagent.domain.sites import Greeting

    with pytest.raises(ValidationError):
        Greeting.model_validate(bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"accent": "red"},
        {"accent": "#ff5917; background:url(x)"},
        {"font": "x; } :host { display: none"},
        {"font": "url(https://evil.example/f.woff)"},
        {"radius_px": 99},
        {"side": "top"},
        {"visualizer": "bars"},
    ],
)
def test_a_theme_takes_plain_colours_and_font_names_only(bad: dict[str, Any]) -> None:
    from pydantic import ValidationError

    from vagent.domain.sites import WidgetTheme

    with pytest.raises(ValidationError):
        WidgetTheme.model_validate(bad)
