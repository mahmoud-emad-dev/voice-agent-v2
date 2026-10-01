import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ModelErrorKind
from vagent.config import Settings
from vagent.main import create_app


def make_client(tmp_path: Path, model: FakeTextModel | None = None) -> TestClient:
    settings = Settings(_env_file=None, observability={"turn_ledger_path": tmp_path / "t.jsonl"})
    return TestClient(create_app(settings, model or FakeTextModel()))


def ledger(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (tmp_path / "t.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_a_turn_over_http_returns_the_reply_and_is_measured(tmp_path: Path) -> None:
    body = {
        "site_id": "demo-perfume",
        "message": "طب والتاني سعره كام؟",
        "history": [
            {"role": "user", "content": "عايز برفان رجالي"},
            {"role": "assistant", "content": "عندنا Sea Musk و Citrus Breeze."},
        ],
    }
    with make_client(tmp_path) as client:
        response = client.post("/api/v1/turns", json=body)

    assert response.status_code == 200
    result = response.json()
    assert result["reply"] == "[fake] طب والتاني سعره كام؟"
    assert result["history_used"] == 2 and result["prompt_version"] == "base_v2"
    [record] = ledger(tmp_path)
    assert record["turn_id"] == result["turn_id"]
    assert record["request_id"] == response.headers["X-Request-ID"]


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
        {
            "site_id": "demo-perfume",
            "message": "hi",
            "history": [{"role": "system", "content": "x"}],
        },
        {
            "site_id": "demo-perfume",
            "message": "hi",
            "history": [{"role": "user", "content": "x"}] * 51,
        },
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
