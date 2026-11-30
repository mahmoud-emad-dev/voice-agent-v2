"""Turn records as OpenTelemetry spans, encoded as an OTLP export request (protobuf).

The JSONL turn ledger stays the source of truth (evaluations read it); spans are a copy
for a trace viewer, sent by adapters/outbound/otlp.py.

Span tree per turn (OpenInference kinds, which trace viewers such as Phoenix group by):
  turn (CHAIN) -> model (LLM) -> one TOOL span per tool call
Timing comes from the record: the model call starts at `record.at`, the turn ends when the
model call does, and tool calls follow the model's tool decision in call order. Tool
offsets are derived from durations, so the spans say `vagent.timing = derived`.

Visitor content is added only when `content` is on: the visitor's message and the reply
on the turn span (the record carries them in memory; the ledger never holds them) and each
tool call's validated arguments on its span.
"""

import json
import os
from collections.abc import Sequence
from datetime import datetime

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, InstrumentationScope, KeyValue
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span, Status

from vagent import __version__
from vagent.observability.measurement import TurnRecord

Value = str | int | float | bool


def _attrs(values: dict[str, Value | None]) -> list[KeyValue]:
    out = []
    for key, value in values.items():
        match value:
            case None:
                continue
            case bool():
                any_value = AnyValue(bool_value=value)
            case int():
                any_value = AnyValue(int_value=value)
            case float():
                any_value = AnyValue(double_value=value)
            case _:
                any_value = AnyValue(string_value=value)
        out.append(KeyValue(key=key, value=any_value))
    return out


def _ns(at: datetime, offset_ms: float = 0) -> int:
    return int(at.timestamp() * 1e9) + int(offset_ms * 1e6)


def turn_spans(record: TurnRecord, *, content: bool = False) -> list[Span]:
    trace_id = os.urandom(16)
    turn_id, model_id = os.urandom(8), os.urandom(8)
    model_ms = record.model_ms or 0
    turn_end = _ns(record.at, model_ms)
    turn_start = turn_end - int((record.turn_ms or model_ms) * 1e6)
    error = record.outcome == "error"
    text = record.text if content else None
    status = Status(
        code=Status.STATUS_CODE_ERROR if error else Status.STATUS_CODE_OK,
        message=record.error_kind or "",
    )
    spans = [
        Span(
            trace_id=trace_id,
            span_id=turn_id,
            name="turn",
            kind=Span.SPAN_KIND_SERVER,
            start_time_unix_nano=turn_start,
            end_time_unix_nano=turn_end,
            status=status,
            attributes=_attrs(
                {
                    "openinference.span.kind": "CHAIN",
                    "session.id": record.session_id,
                    "vagent.turn_id": record.turn_id,
                    "vagent.request_id": record.request_id,
                    "vagent.site_id": record.site_id,
                    "vagent.outcome": record.outcome,
                    "vagent.error_kind": record.error_kind,
                    "vagent.prompt_version": record.prompt_version,
                    "vagent.prompt_sha": record.prompt_sha,
                    "vagent.context_policy": record.context_policy,
                    "vagent.message_chars": record.message_chars,
                    "vagent.reply_chars": record.reply_chars,
                    "vagent.page_source": record.page_source,
                    "vagent.tool_rounds": record.tool_rounds,
                    "vagent.cost_usd": record.cost_usd,
                    "vagent.role": record.role,
                    "vagent.model_tier": record.model_tier,
                    "vagent.delegation_id": record.delegation_id,
                    "vagent.execution_path": record.execution_path,
                    "vagent.execution_reason": record.execution_reason,
                    "vagent.escalation": record.escalation,
                    "vagent.specialist": record.specialist,
                    "input.value": text.message if text else None,
                    "output.value": text.reply if text else None,
                }
            ),
        ),
        Span(
            trace_id=trace_id,
            span_id=model_id,
            parent_span_id=turn_id,
            name=f"model {record.model_id}",
            kind=Span.SPAN_KIND_CLIENT,
            start_time_unix_nano=_ns(record.at),
            end_time_unix_nano=turn_end,
            status=status,
            attributes=_attrs(
                {
                    "openinference.span.kind": "LLM",
                    "llm.provider": record.route,
                    "llm.model_name": record.reported_model or record.model_id,
                    "llm.token_count.prompt": record.input_tokens,
                    "llm.token_count.completion": record.output_tokens,
                    "llm.token_count.prompt_details.cache_read": record.cached_input_tokens,
                    "vagent.protocol": record.protocol,
                    "vagent.lane": record.lane,
                    "vagent.estimated_input_tokens": record.estimated_input_tokens,
                    "vagent.usage_source": record.usage_source,
                    "vagent.ttft_ms": record.ttft_ms,
                    "vagent.connect_ms": record.connect_ms,
                    "vagent.finish_reason": record.finish_reason,
                    "vagent.model_calls": record.model_calls,
                }
            ),
        ),
    ]
    offset = record.tool_decision_ms or 0
    for call in record.tool_calls:
        spans.append(
            Span(
                trace_id=trace_id,
                span_id=os.urandom(8),
                parent_span_id=model_id,
                name=f"tool {call.name}",
                kind=Span.SPAN_KIND_INTERNAL,
                start_time_unix_nano=_ns(record.at, offset),
                end_time_unix_nano=_ns(record.at, offset + call.ms),
                status=Status(
                    code=Status.STATUS_CODE_OK if call.status == "ok" else Status.STATUS_CODE_ERROR,
                    message=call.error or "",
                ),
                attributes=_attrs(
                    {
                        "openinference.span.kind": "TOOL",
                        "tool.name": call.name,
                        "vagent.timing": "derived",
                        "vagent.tool_round": call.round,
                        "vagent.tool_status": call.status,
                        "vagent.result_tokens": call.result_tokens,
                        "vagent.retrieval.degraded": (call.retrieval or {}).get("degraded"),
                        "input.value": json.dumps(call.args, ensure_ascii=False)
                        if content and call.args is not None
                        else None,
                    }
                ),
            )
        )
        offset += call.ms
    return spans


def export_request(spans: Sequence[Span], *, service: str, environment: str) -> bytes:
    resource = Resource(
        attributes=_attrs(
            {
                "service.name": service,
                "service.version": __version__,
                "deployment.environment.name": environment,
                # Phoenix files spans under this project (unset: its default project).
                "openinference.project.name": service,
            }
        )
    )
    scope = InstrumentationScope(name="vagent", version=__version__)
    request = ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(resource=resource, scope_spans=[ScopeSpans(scope=scope, spans=spans)])
        ]
    )
    return bytes(request.SerializeToString())
