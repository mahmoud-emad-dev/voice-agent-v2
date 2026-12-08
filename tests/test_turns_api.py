import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import Visitor
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ModelErrorKind, ToolCall
from vagent.config import Settings
from vagent.main import create_app


def make_client(tmp_path: Path, model: FakeTextModel | None = None) -> TestClient:
    settings = Settings(_env_file=None, observability={"turn_ledger_path": tmp_path / "t.jsonl"})
    return TestClient(create_app(settings, model or FakeTextModel()))


def ledger(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (tmp_path / "t.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_a_conversation_over_http_keeps_its_history_on_the_server(tmp_path: Path) -> None:
    model = FakeTextModel()
    with make_client(tmp_path, model) as client:
        visitor = Visitor(client, "demo-perfume")
        first = visitor.post("/api/v1/turns", json={"message": "عايز برفان رجالي"})
        session_id = first.json()["session_id"]
        second = visitor.post(
            "/api/v1/turns", json={"session_id": session_id, "message": "والتاني؟"}
        )

    assert first.status_code == second.status_code == 200
    result = second.json()
    assert result["reply"] == "[fake] والتاني؟" and result["session_id"] == session_id
    assert result["recent_messages"] == 2 and result["prompt_version"] == "base_v4"
    # The client sent only the new message; the server supplied the earlier turn.
    assert [m.content for m in model.calls[1][1]][:2] == [
        "عايز برفان رجالي",
        "[fake] عايز برفان رجالي",
    ]
    records = ledger(tmp_path)
    assert [r["session_id"] for r in records] == [session_id, session_id]
    assert records[1]["request_id"] == second.headers["X-Request-ID"]


def test_an_unknown_session_is_404_so_the_client_starts_over(tmp_path: Path) -> None:
    body = {"session_id": "x" * 22, "message": "hi"}
    with make_client(tmp_path) as client:
        response = Visitor(client, "demo-perfume").post("/api/v1/turns", json=body)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "unknown_session"


def test_unknown_site_is_404_not_a_default_site(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        response = client.post("/api/v1/widget/bootstrap", json={"site_id": "other-shop"})

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "unknown_site"


def test_another_visitors_session_is_404_like_a_missing_one(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        mine = Visitor(client, "demo-perfume")
        session_id = mine.post("/api/v1/turns", json={"message": "hi"}).json()["session_id"]
        theirs = Visitor(client, "demo-perfume").post(
            "/api/v1/turns", json={"session_id": session_id, "message": "show me"}
        )
        other_site = Visitor(client, "demo-electronics").post(
            "/api/v1/turns", json={"session_id": session_id, "message": "show me"}
        )

    assert theirs.status_code == other_site.status_code == 404


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer ", "Bearer v1.e30.AAAA", "Basic abc", "Bearer not-a-token"],
)
def test_a_turn_needs_a_valid_visitor_token(tmp_path: Path, authorization: str | None) -> None:
    model = FakeTextModel()
    headers = {"Authorization": authorization} if authorization else {}
    with make_client(tmp_path, model) as client:
        response = client.post("/api/v1/turns", json={"message": "hi"}, headers=headers)

    assert response.status_code == 401
    assert response.json()["detail"] == {"code": "invalid_token"}
    assert response.headers["WWW-Authenticate"] == "Bearer" and model.calls == []


def test_a_browser_cannot_pick_its_site_in_the_body(tmp_path: Path) -> None:
    # The token says demo-perfume; a body naming another site is not even accepted.
    with make_client(tmp_path) as client:
        visitor = Visitor(client, "demo-perfume")
        response = visitor.post(
            "/api/v1/turns", json={"site_id": "demo-electronics", "message": "hi"}
        )

    assert response.status_code == 422


def test_a_returning_browser_keeps_its_visitor(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        first = Visitor(client, "demo-perfume")
        again = client.post(
            "/api/v1/widget/bootstrap", json={"site_id": "demo-perfume", "token": first.token}
        )
        elsewhere = client.post(
            "/api/v1/widget/bootstrap", json={"site_id": "demo-electronics", "token": first.token}
        )
        tokens = client.app.state.tokens  # type: ignore[attr-defined]
        same = tokens.verify(again.json()["token"]).visitor_id
        other = tokens.verify(elsewhere.json()["token"]).visitor_id

    assert again.headers["Cache-Control"] == "no-store"
    assert same == tokens.verify(first.token).visitor_id
    # A token is for its own site only: another site makes a new visitor.
    assert other != same


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("timeout", 504, "model_timeout"),
        ("rate_limited", 503, "model_rate_limited"),
        ("malformed", 502, "model_error"),
    ],
)
def test_model_failures_map_to_gateway_errors_and_are_recorded(
    tmp_path: Path, kind: ModelErrorKind, status: int, code: str
) -> None:
    with make_client(tmp_path, FakeTextModel(fail_with=kind)) as client:
        response = Visitor(client, "demo-perfume").post("/api/v1/turns", json={"message": "hi"})

    assert response.status_code == status
    assert response.json()["detail"] == {"code": code, "kind": kind}
    assert [(r["outcome"], r["error_kind"]) for r in ledger(tmp_path)] == [("error", kind)]


@pytest.mark.parametrize(
    "body",
    [
        {"message": ""},
        # The client no longer sends history; the server holds it.
        {"message": "hi", "history": []},
        {"session_id": "../../etc", "message": "hi"},
    ],
)
def test_invalid_requests_are_rejected_before_the_model(tmp_path: Path, body: Any) -> None:
    model = FakeTextModel()
    with make_client(tmp_path, model) as client:
        response = Visitor(client, "demo-perfume").post("/api/v1/turns", json=body)

    assert response.status_code == 422
    assert model.calls == []


@pytest.mark.parametrize(("origins", "allowed"), [(["http://localhost:8080"], True), ([], False)])
def test_only_configured_browser_origins_may_call_the_api(
    tmp_path: Path, origins: list[str], allowed: bool
) -> None:
    settings = Settings(
        _env_file=None,
        http={"cors_origins": origins},
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
    )
    preflight = {
        "Origin": "http://localhost:8080",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    }
    with TestClient(create_app(settings, FakeTextModel())) as client:
        response = client.options("/api/v1/turns", headers=preflight)

    granted = response.headers.get("access-control-allow-origin") == "http://localhost:8080"
    assert granted is allowed


def sse_events(text: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def test_a_streamed_tool_turn_sends_activity_page_commands_and_text_in_order(
    tmp_path: Path,
) -> None:
    search = ToolCall("c1", "search_products", {"category": "smartwatches", "sort": "price_asc"})
    model = FakeTextModel(scripts=[[[search], "Samsung Galaxy Watch (46 mm) is 718 SAR."]])
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        model={"tools": True},
    )
    with TestClient(create_app(settings, model)) as client:
        response = Visitor(client, "demo-electronics").post(
            "/api/v1/turns/stream", json={"message": "cheapest?"}
        )

    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response.text)
    kinds = [kind for kind, _ in events]
    assert kinds[:4] == ["turn_started", "tool_started", "tool_finished", "ui_commands"]
    assert kinds[-1] == "assistant_done"
    ui = [data for kind, data in events if kind == "ui_commands"]
    assert [(u["seq"], u["commands"][0]["type"]) for u in ui] == [
        (0, "show_products"),
        (1, "highlight_products"),
    ]
    # The highlight comes while the text streams, once the name has appeared.
    first_text = kinds.index("assistant_text_delta")
    assert first_text < kinds.index("ui_commands", 4) < len(kinds) - 1
    done = events[-1][1]["result"]
    assert done["reply"].startswith("Samsung") and len(done["ui"]) == 2


def test_stream_errors_arrive_as_an_error_event(tmp_path: Path) -> None:
    body = {"session_id": "x" * 22, "message": "hi"}
    with make_client(tmp_path) as client:
        response = Visitor(client, "demo-perfume").post("/api/v1/turns/stream", json=body)

    assert response.status_code == 200
    assert sse_events(response.text) == [
        ("error", {"type": "error", "code": "unknown_session", "retryable": False})
    ]


def test_ui_acks_are_recorded_for_a_known_session_only(tmp_path: Path) -> None:
    acks = [{"seq": 0, "type": "show_products", "status": "done", "ms": 42.0}]
    with make_client(tmp_path) as client:
        visitor = Visitor(client, "demo-electronics")
        turn = visitor.post("/api/v1/turns", json={"message": "hi"})
        session_id, turn_id = turn.json()["session_id"], turn.json()["turn_id"]
        body = {"session_id": session_id, "acks": acks}
        ok = visitor.post(f"/api/v1/turns/{turn_id}/ui-acks", json=body)
        other_site = Visitor(client, "demo-perfume").post(
            f"/api/v1/turns/{turn_id}/ui-acks", json=body
        )

    assert ok.status_code == 204 and other_site.status_code == 404
    ack = ledger(tmp_path)[-1]
    assert ack["kind"] == "ui_ack" and ack["turn_id"] == turn_id
    assert ack["acks"] == [
        {"seq": 0, "type": "show_products", "status": "done", "detail": None, "ms": 42.0}
    ]


def test_typed_highlight_final_ack_keeps_turn_and_sequence(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        visitor = Visitor(client, "demo-electronics")
        turn = visitor.post("/api/v1/turns", json={"message": "hi"}).json()
        url = f"/api/v1/turns/{turn['turn_id']}/ui-acks"
        ack = {"seq": 2, "type": "highlight_products", "status": "done", "shown": ["NB-PH-001"]}
        for update in (ack, {**ack, "final": True, "shown": ["NB-PH-001", "NB-PH-002"]}):
            res = visitor.post(url, json={"session_id": turn["session_id"], "acks": [update]})
            assert res.status_code == 204

    initial, final = ledger(tmp_path)[-2:]
    assert initial["turn_id"] == final["turn_id"] == turn["turn_id"]
    assert initial["acks"][0]["seq"] == final["acks"][0]["seq"] == 2
    assert "final" not in initial["acks"][0]
    assert final["acks"][0]["final"] is True
    assert final["acks"][0]["shown"] == ["NB-PH-001", "NB-PH-002"]


def test_only_the_visitors_confirm_adds_to_the_cart_and_only_once(tmp_path: Path) -> None:
    propose = ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "256"})
    look = ToolCall("c2", "get_cart", {})
    # The model claims it added the phone; its words change nothing.
    model = FakeTextModel(scripts=[[[propose], "Done, I added it to your cart."], [[look], "ok"]])
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        model={"tools": True},
    )
    site = "demo-electronics"
    with TestClient(create_app(settings, model)) as client:
        visitor = Visitor(client, site)
        events = sse_events(visitor.post("/api/v1/turns/stream", json={"message": "add it"}).text)
        offer = next(d for k, d in events if k == "ui_commands")["commands"][0]
        session_id = events[-1][1]["result"]["session_id"]

        def confirm(key: str, who: Visitor = visitor) -> Any:
            body = {"session_id": session_id, "idempotency_key": key}
            return who.post(f"/api/v1/cart/proposals/{offer['proposal_id']}/confirm", json=body)

        # Another visitor (same site, or another) cannot confirm this visitor's offer.
        foreign = confirm("click-0001", Visitor(client, "demo-perfume"))
        stranger = confirm("click-0001", Visitor(client, site))
        first, retry = confirm("click-0001"), confirm("click-0001")
        later = visitor.post(
            "/api/v1/turns", json={"session_id": session_id, "message": "what's in my cart?"}
        )

    assert offer["type"] == "show_cart_proposal" and offer["unit_price"] == 4699
    assert foreign.status_code == stranger.status_code == 404
    assert first.json()["status"] == "added" and first.json()["cart_count"] == 1
    assert retry.json()["status"] == "already_added" and retry.json()["cart_count"] == 1
    cart = later.json()["tools"][0]
    assert cart["name"] == "get_cart" and cart["status"] == "ok"
    effects = [r for r in ledger(tmp_path) if r["kind"] == "cart_effect"]
    assert [(e["status"], e["idempotency_key"]) for e in effects] == [
        ("added", "click-0001"),
        ("already_added", "click-0001"),
    ]


def test_a_deployment_can_offer_fewer_tools(tmp_path: Path) -> None:
    policy = ToolCall("c1", "get_policy", {"topic": "shipping"})
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        model={"tools": True},
        tools={"only": ["search_products", "get_product"]},
    )
    model = FakeTextModel(scripts=[[[policy], "ok"]])
    with TestClient(create_app(settings, model)) as client:
        Visitor(client, "demo-electronics").post("/api/v1/turns", json={"message": "fees?"})

    record = ledger(tmp_path)[-1]
    assert record["tool_calls"][0]["status"] == "unknown_tool"  # not offered here
