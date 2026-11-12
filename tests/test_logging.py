import asyncio
import json
import logging
from pathlib import Path

import httpx2
import pytest
import structlog
from fastapi.testclient import TestClient

from tests.conftest import Postgres, Visitor
from vagent.adapters.outbound.commerce.woocommerce import WooClient, WooCommerce, WooConnection
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.config import Settings
from vagent.domain.commerce import OrderProof
from vagent.main import create_app
from vagent.observability.logging import configure_logging


def test_app_and_library_logs_are_json_lines_of_one_shape(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(Settings(_env_file=None))
    with TestClient(app):
        structlog.stdlib.get_logger("vagent.test").info("from app", answer=42)
        logging.getLogger("some.library").warning("from library")
    run_id = app.state.run_id

    lines = {line["event"]: line for line in map(json.loads, capsys.readouterr().err.splitlines())}
    app_line, library_line = lines["from app"], lines["from library"]
    assert app_line["answer"] == 42
    assert library_line["logger"] == "some.library"
    assert library_line["level"] == "warning"
    for line in (app_line, library_line, lines["startup complete"]):
        assert line["run_id"] == run_id
        assert {"timestamp", "service", "environment"} <= line.keys()


def test_keys_never_reach_the_logs_or_the_turn_ledger(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, postgres: Postgres
) -> None:
    # A deployment's settings: real protocol, model and embedding keys, a database password,
    # staging. The fake model answers (no network); everything the process writes is then
    # searched for the secrets.
    ledger = tmp_path / "turns.jsonl"
    db_password = postgres.app_url.password
    assert db_password
    settings = Settings(
        _env_file=None,
        runtime={"environment": "staging"},
        database={"url": postgres.sync_url(postgres.app_url)},
        identity={"token_secret": "token-secret-0123456789-0123456789"},
        observability={"turn_ledger_path": ledger, "log_level": "DEBUG"},
        model={
            "protocol": "gemini_live",
            "route": "gemini",
            "model_id": "a-live-model",
            "base_url": "wss://model.example",
            "api_key": "model-key-0123456789",
        },
        retrieval={"embedding_api_key": "embed-key-0123456789"},
    )
    with TestClient(create_app(settings, FakeTextModel())) as client:
        visitor = Visitor(client, "demo-electronics")
        reply = visitor.post("/api/v1/turns", json={"message": "hello"})
        assert reply.status_code == 200

    written = capsys.readouterr().err + ledger.read_text(encoding="utf-8")
    assert "startup complete" in written and '"kind":"turn"' in written
    assert "model-key" not in written and "embed-key" not in written
    assert str(db_password) not in written and "token-secret" not in written
    # A visitor token is a credential: neither it nor its signature is written anywhere.
    assert visitor.token not in written and visitor.token.rsplit(".", 1)[1] not in written


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
def test_shop_request_queries_never_reach_the_logs(
    level: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # The real logging setup at the deployed level: an order lookup sends its key and email
    # in the query, and the HTTP library would log the full URL at INFO.
    configure_logging(Settings(_env_file=None, observability={"log_level": level}))

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={"code": "woocommerce_rest_invalid_order"})

    async def lookup() -> None:
        connection = WooConnection(
            base_url="https://shop.example",
            home_url="https://shop.example",
            consumer_key="ck_public",
            consumer_secret="cs_secret",
        )
        shop = WooCommerce(WooClient(connection, transport=httpx2.MockTransport(answer)))
        proof = OrderProof(order_id=53, order_key="wc_order_SECRETKEY1", email="a@b.example")
        assert await shop.order(proof) is None
        await shop.aclose()

    asyncio.run(lookup())
    logged = capsys.readouterr().err
    assert '/order/{id}"' in logged  # our own line: the path template only
    assert "SECRETKEY" not in logged
    assert "billing_email" not in logged
    assert "a@b.example" not in logged
