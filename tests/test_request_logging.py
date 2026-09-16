import json

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient

from vagent.config import Settings
from vagent.main import create_app


def make_app() -> FastAPI:
    app = create_app(Settings(_env_file=None))

    async def logs_inside_handler() -> dict[str, str]:
        structlog.stdlib.get_logger("vagent.test").info("inside handler")
        return {}

    async def fails() -> None:
        raise RuntimeError("boom")

    app.add_api_route("/test/logs", logs_inside_handler)
    app.add_api_route("/test/fails", fails)
    return app


def log_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    return [json.loads(line) for line in capsys.readouterr().err.splitlines() if line]


def test_request_id_is_returned_and_on_every_log_line_of_the_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with TestClient(make_app()) as client:
        response = client.get("/test/logs?email=someone@example.com")

    request_id = response.headers["X-Request-ID"]
    lines = [line for line in log_lines(capsys) if line.get("request_id") == request_id]
    assert [line["event"] for line in lines] == ["inside handler", "request"]

    access = lines[-1]
    assert access["method"] == "GET"
    assert access["path"] == "/test/logs"  # query string is never logged
    assert access["status"] == 200
    assert isinstance(access["duration_ms"], float)
    assert {"timestamp", "level", "service", "environment", "run_id"} <= access.keys()


@pytest.mark.parametrize(
    ("incoming", "kept"),
    [("trace-42.a_b", True), ("x" * 65, False), ('a" "level":"error', False)],
)
def test_caller_request_id_is_kept_only_when_safe(incoming: str, kept: bool) -> None:
    with TestClient(make_app()) as client:
        response = client.get("/health/live", headers={"X-Request-ID": incoming})

    assert (response.headers["X-Request-ID"] == incoming) is kept


def test_unhandled_error_returns_500_with_request_id_and_logs_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The default client re-raises server errors: passing proves the error was handled.
    with TestClient(make_app()) as client:
        response = client.get("/test/fails", headers={"X-Request-ID": "req-1"})

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "req-1"
    assert response.json() == {"detail": "Internal Server Error"}
    errors = [line for line in log_lines(capsys) if "exception" in line]
    assert len(errors) == 1
    assert errors[0]["request_id"] == "req-1"
    assert errors[0]["level"] == "error"
    assert errors[0]["status"] == 500
    assert "RuntimeError: boom" in str(errors[0]["exception"])
