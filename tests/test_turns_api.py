import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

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
        first = client.post(
            "/api/v1/turns", json={"site_id": "demo-perfume", "message": "عايز برفان رجالي"}
        )
        session_id = first.json()["session_id"]
        second = client.post(
            "/api/v1/turns",
            json={"site_id": "demo-perfume", "session_id": session_id, "message": "والتاني؟"},
        )

    assert first.status_code == second.status_code == 200
    result = second.json()
    assert result["reply"] == "[fake] والتاني؟" and result["session_id"] == session_id
    assert result["recent_messages"] == 2 and result["prompt_version"] == "base_v3"
    # The client sent only the new message; the server supplied the earlier turn.
    assert [m.content for m in model.calls[1][1]][:2] == [
        "عايز برفان رجالي",
        "[fake] عايز برفان رجالي",
    ]
    records = ledger(tmp_path)
    assert [r["session_id"] for r in records] == [session_id, session_id]
    assert records[1]["request_id"] == second.headers["X-Request-ID"]


def test_an_unknown_session_is_404_so_the_client_starts_over(tmp_path: Path) -> None:
    body = {"site_id": "demo-perfume", "session_id": "x" * 22, "message": "hi"}
    with make_client(tmp_path) as client:
        response = client.post("/api/v1/turns", json=body)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "unknown_session"


def test_unknown_site_is_404_not_a_default_site(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        response = client.post("/api/v1/turns", json={"site_id": "other-shop", "message": "hi"})

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "unknown_site"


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
        response = client.post("/api/v1/turns", json={"site_id": "demo-perfume", "message": "hi"})

    assert response.status_code == status
    assert response.json()["detail"] == {"code": code, "kind": kind}
    assert [(r["outcome"], r["error_kind"]) for r in ledger(tmp_path)] == [("error", kind)]


@pytest.mark.parametrize(
    "body",
    [
        {"site_id": "demo-perfume", "message": ""},
        # The client no longer sends history; the server holds it.
        {"site_id": "demo-perfume", "message": "hi", "history": []},
        {"site_id": "demo-perfume", "session_id": "../../etc", "message": "hi"},
    ],
)
def test_invalid_requests_are_rejected_before_the_model(tmp_path: Path, body: Any) -> None:
    model = FakeTextModel()
    with make_client(tmp_path, model) as client:
        response = client.post("/api/v1/turns", json=body)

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
        "Access-Control-Request-Headers": "content-type",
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
        response = client.post(
            "/api/v1/turns/stream", json={"site_id": "demo-electronics", "message": "cheapest?"}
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
    with make_client(tmp_path) as client:
        response = client.post("/api/v1/turns/stream", json={"site_id": "nope", "message": "hi"})

    assert response.status_code == 200
    assert sse_events(response.text) == [
        ("error", {"type": "error", "code": "unknown_site", "retryable": False})
    ]


def test_ui_acks_are_recorded_for_a_known_session_only(tmp_path: Path) -> None:
    acks = [{"seq": 0, "type": "show_products", "status": "done", "ms": 42.0}]
    with make_client(tmp_path) as client:
        turn = client.post("/api/v1/turns", json={"site_id": "demo-electronics", "message": "hi"})
        session_id, turn_id = turn.json()["session_id"], turn.json()["turn_id"]
        ok = client.post(
            f"/api/v1/turns/{turn_id}/ui-acks",
            json={"site_id": "demo-electronics", "session_id": session_id, "acks": acks},
        )
        other_site = client.post(
            f"/api/v1/turns/{turn_id}/ui-acks",
            json={"site_id": "demo-perfume", "session_id": session_id, "acks": acks},
        )

    assert ok.status_code == 204 and other_site.status_code == 404
    ack = ledger(tmp_path)[-1]
    assert ack["kind"] == "ui_ack" and ack["turn_id"] == turn_id
    assert ack["acks"] == [
        {"seq": 0, "type": "show_products", "status": "done", "detail": None, "ms": 42.0}
    ]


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
        events = sse_events(
            client.post("/api/v1/turns/stream", json={"site_id": site, "message": "add it"}).text
        )
        offer = next(d for k, d in events if k == "ui_commands")["commands"][0]
        session_id = events[-1][1]["result"]["session_id"]

        def confirm(key: str, site_id: str = site) -> Any:
            body = {"site_id": site_id, "session_id": session_id, "idempotency_key": key}
            return client.post(f"/api/v1/cart/proposals/{offer['proposal_id']}/confirm", json=body)

        foreign = confirm("click-0001", "demo-perfume")
        first, retry = confirm("click-0001"), confirm("click-0001")
        later = client.post(
            "/api/v1/turns",
            json={"site_id": site, "session_id": session_id, "message": "what's in my cart?"},
        )

    assert offer["type"] == "show_cart_proposal" and offer["unit_price"] == 4699
    assert foreign.status_code == 404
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
        client.post("/api/v1/turns", json={"site_id": "demo-electronics", "message": "fees?"})

    record = ledger(tmp_path)[-1]
    assert record["tool_calls"][0]["status"] == "unknown_tool"  # not offered here
