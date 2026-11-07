"""Turn records as OTLP spans, and an exporter that never costs a turn."""

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

from tests.conftest import Visitor
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.otlp import TraceExporter
from vagent.application.ports import ToolCall
from vagent.config import Settings
from vagent.main import create_app
from vagent.observability.measurement import TurnRecord
from vagent.observability.otel import export_request, turn_spans

SEARCH = ToolCall("c1", "search_products", {"query": "gaming laptop"})


def tool_turn_record(tmp_path: Path) -> TurnRecord:
    """A real record: one tool round, then the reply, through the app with the fake model."""
    ledger = tmp_path / "turns.jsonl"
    model = FakeTextModel(scripts=[[[SEARCH], "Here are two."]])
    settings = Settings(
        _env_file=None, observability={"turn_ledger_path": ledger}, model={"tools": True}
    )
    with TestClient(create_app(settings, model)) as client:
        reply = Visitor(client, "demo-electronics").post(
            "/api/v1/turns", json={"message": "a gaming laptop"}
        )
        assert reply.status_code == 200
    return TurnRecord.model_validate_json(ledger.read_text(encoding="utf-8").splitlines()[0])


def attrs(span: Span) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kv in span.attributes:
        out[kv.key] = getattr(kv.value, kv.value.WhichOneof("value") or "string_value")
    return out


def test_a_turn_maps_to_a_turn_model_and_tool_span_tree(tmp_path: Path) -> None:
    record = tool_turn_record(tmp_path)
    body = export_request(turn_spans(record), service="vagent", environment="staging")
    request = ExportTraceServiceRequest.FromString(body)

    resource = request.resource_spans[0]
    assert {kv.key: kv.value.string_value for kv in resource.resource.attributes}[
        "service.name"
    ] == "vagent"
    turn, model, tool = resource.scope_spans[0].spans
    assert len({turn.trace_id, model.trace_id, tool.trace_id}) == 1
    assert model.parent_span_id == turn.span_id and tool.parent_span_id == model.span_id
    assert turn.status.code == Status.STATUS_CODE_OK

    assert attrs(turn)["openinference.span.kind"] == "CHAIN"
    assert attrs(turn)["session.id"] == record.session_id
    assert attrs(turn)["vagent.turn_id"] == record.turn_id
    assert attrs(model)["openinference.span.kind"] == "LLM"
    assert attrs(model)["llm.model_name"] == "fake-echo"
    assert attrs(model)["llm.token_count.prompt"] == record.input_tokens
    assert attrs(tool)["tool.name"] == "search_products"
    assert attrs(tool)["vagent.timing"] == "derived"

    # Timing from the record: the model call starts at `at` and ends the turn.
    assert record.model_ms is not None and record.turn_ms is not None
    at_ns = int(record.at.timestamp() * 1e9)
    assert model.start_time_unix_nano == at_ns
    assert turn.end_time_unix_nano == model.end_time_unix_nano
    assert turn.end_time_unix_nano - turn.start_time_unix_nano == int(record.turn_ms * 1e6)
    assert model.start_time_unix_nano <= tool.start_time_unix_nano <= tool.end_time_unix_nano


def test_spans_name_their_service_and_trace_viewer_project() -> None:
    request = ExportTraceServiceRequest.FromString(
        export_request([], service="vagent", environment="staging")
    )
    resource = {
        kv.key: kv.value.string_value for kv in request.resource_spans[0].resource.attributes
    }
    assert resource["service.name"] == resource["openinference.project.name"] == "vagent"
    assert resource["deployment.environment.name"] == "staging"


def test_visitor_derived_content_is_left_out_unless_allowed(tmp_path: Path) -> None:
    record = tool_turn_record(tmp_path)
    assert "input.value" not in attrs(turn_spans(record)[2])
    assert "gaming laptop" in attrs(turn_spans(record, content=True)[2])["input.value"]


def test_visitor_text_reaches_spans_only_when_allowed_and_never_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submitted: list[TurnRecord] = []
    monkeypatch.setattr(TraceExporter, "submit", lambda _, record: submitted.append(record))
    ledger = tmp_path / "turns.jsonl"
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": ledger, "otlp_endpoint": "http://127.0.0.1:9"},
    )
    with TestClient(create_app(settings, FakeTextModel(scripts=[["Sure."]]))) as client:
        message = {"message": "my secret wish"}
        visitor = Visitor(client, "demo-electronics")
        assert visitor.post("/api/v1/turns", json=message).status_code == 200
    assert "secret wish" not in ledger.read_text(encoding="utf-8")
    turn = turn_spans(submitted[0], content=True)[0]
    assert attrs(turn)["input.value"] == "my secret wish"
    assert attrs(turn)["output.value"] == "Sure."
    assert "input.value" not in attrs(turn_spans(submitted[0])[0])


def test_a_failed_turn_is_an_error_span(tmp_path: Path) -> None:
    record = tool_turn_record(tmp_path).model_copy(
        update={"outcome": "error", "error_kind": "timeout"}
    )
    turn = turn_spans(record)[0]
    assert turn.status.code == Status.STATUS_CODE_ERROR and turn.status.message == "timeout"


def test_the_exporter_posts_protobuf_batches_and_counts_what_it_drops(tmp_path: Path) -> None:
    record = tool_turn_record(tmp_path)
    received: list[httpx2.Request] = []
    answers = iter([200, 503])

    def backend(request: httpx2.Request) -> httpx2.Response:
        received.append(request)
        return httpx2.Response(next(answers))

    def exporter() -> TraceExporter:
        return TraceExporter(
            "http://traces.example/", service="vagent", environment="staging",
            authorization="Bearer t0ken", queue_size=2,
            client=httpx2.AsyncClient(transport=httpx2.MockTransport(backend)),
        )  # fmt: skip

    async def run() -> tuple[TraceExporter, TraceExporter]:
        accepted = exporter()
        for _ in range(3):  # before the sender runs: the third finds the queue full
            accepted.submit(record)
        accepted.start()
        await accepted.aclose()  # drains the queue: one batch of two, answered 200
        refused = exporter()
        refused.start()
        refused.submit(record)
        await refused.aclose()  # answered 503
        return accepted, refused

    accepted, refused = asyncio.run(run())
    assert (accepted.sent, accepted.dropped) == (2, 1)
    assert (refused.sent, refused.dropped) == (0, 1)
    first = received[0]
    assert str(first.url) == "http://traces.example/v1/traces"
    assert first.headers["content-type"] == "application/x-protobuf"
    assert first.headers["authorization"] == "Bearer t0ken"
    spans = ExportTraceServiceRequest.FromString(first.content).resource_spans[0].scope_spans[0]
    assert len(spans.spans) == 6  # two turns of three spans


def test_a_backend_that_is_down_never_fails_a_turn(tmp_path: Path) -> None:
    ledger = tmp_path / "turns.jsonl"
    settings = Settings(
        _env_file=None,
        # Nothing listens on the discard port: every send fails at once.
        observability={"turn_ledger_path": ledger, "otlp_endpoint": "http://127.0.0.1:9"},
    )
    app = create_app(settings, FakeTextModel())
    with TestClient(app) as client:
        reply = Visitor(client, "demo-electronics").post("/api/v1/turns", json={"message": "hi"})
        assert reply.status_code == 200
        exporter = app.state.trace_exporter
    assert exporter.dropped == 1 and exporter.sent == 0
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1  # the ledger has it


def test_no_endpoint_means_no_exporter() -> None:
    app = create_app(Settings(_env_file=None), FakeTextModel())
    with TestClient(app):
        assert app.state.trace_exporter is None
