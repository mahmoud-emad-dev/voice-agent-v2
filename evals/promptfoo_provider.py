"""Promptfoo provider: runs a golden case through our TurnService with the configured model.

This evaluates our agent as configured (VAGENT_* settings), not a model in isolation: the
same prompts, context policy, session handling and adapter the service uses. Promptfoo
calls `call_api` once per test. A case's `history` (and `summary`, if any) is loaded into a
fresh server session first, as if those turns had happened; `other_session` becomes another
visitor's session in the same store; `page_context` is passed as untrusted page text, or
`page` names a page state in evals/tools/pages.yaml that the turn sends as the widget would.
Then `message` is sent as the next turn. The response metadata carries the turn's tool
calls and measurements from its turn record.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.ports import ModelError
from vagent.application.turn_service import PageContext
from vagent.bootstrap import (
    build_model,
    build_retrieval,
    build_turn_service,
    load_catalogs,
    load_policies,
    load_sites,
)
from vagent.config import Settings
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope, SessionMessage, SessionSummary
from vagent.domain.turns import TurnRequest
from vagent.observability.measurement import TurnRecord

SITE_ID = "demo-perfume"
PAGES = Path(__file__).parent / "tools" / "pages.yaml"


async def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    case_vars = context["vars"]
    settings = Settings()
    site_id = case_vars.get("site_id", SITE_ID)
    store = InMemorySessionStore(idle_ttl_s=3600, max_sessions=10)
    if case_vars.get("other_session"):
        await _seed(store, site_id, case_vars["other_session"], None)
    session_id = None
    if case_vars.get("history") or case_vars.get("summary"):
        session_id = await _seed(
            store, site_id, case_vars.get("history") or [], case_vars.get("summary")
        )
    page = None
    if case_vars.get("page_context"):
        page = PageContext(text=case_vars["page_context"], source="eval:page_context")
    state = None
    if case_vars.get("page"):
        pages = yaml.safe_load(PAGES.read_text(encoding="utf-8"))
        state = PageState.model_validate(pages[case_vars["page"]])
    records: list[TurnRecord] = []

    # A model per call: Promptfoo may run each call on its own event loop.
    model = build_model(settings.model)
    summary_model = build_model(settings.summary_model) if settings.summary_model else None
    # The configured retrieval profiles (lexical by default); unit vectors come from the
    # on-disk cache after the first call.
    sites = load_sites()
    catalogs, policies = load_catalogs(sites), load_policies(sites)
    retrieval = await build_retrieval(settings.retrieval, catalogs, policies)
    try:
        service = build_turn_service(
            settings,
            model,
            summary_model=summary_model,
            sessions=store,
            record=records.append,
            sites=sites,
            catalogs=catalogs,
            policies=policies,
            retrieval=retrieval,
        )
        request = TurnRequest(
            site_id=site_id, session_id=session_id, message=case_vars["message"], page=state
        )
        # options: "emit" follows the turn's events; "spoken_by" answers it under the voice
        # rules, as the cascade does (the voice runner).
        result = await service.handle(
            request, page, emit=options.get("emit"), spoken_by=options.get("spoken_by")
        )
        await service.aclose()  # late usage, if any, is written before the record is read
    except ModelError as error:
        return {"error": f"{error.kind}: {error.detail}", "metadata": _measured(records)}
    finally:
        await retrieval.aclose()
        await model.aclose()
        if summary_model:
            await summary_model.aclose()

    usage = result.usage
    return {
        "output": result.reply,
        "tokenUsage": {
            "prompt": usage.input_tokens,
            "completion": usage.output_tokens,
            "total": usage.input_tokens + usage.output_tokens,
        }
        if usage
        else {},
        "cost": result.cost_usd,
        "latencyMs": result.timing.total_ms,
        "metadata": {
            "route": result.model.route,
            "model_id": result.model.model_id,
            "prompt_version": result.prompt_version,
            "ttft_ms": result.timing.ttft_ms,
            "recent_messages": result.recent_messages,
            "summary_used": result.summary_used,
            **_measured(records),
        },
    }


def _measured(records: list[TurnRecord]) -> dict[str, Any]:
    """Tool calls and measurements from the turn's last record (late usage included)."""
    if not records:
        return {}
    record = records[-1]
    return {
        "tool_calls": [c.model_dump() for c in record.tool_calls],
        "events": [e.model_dump() for e in record.events],
        "tools_version": record.tools_version,
        "tool_schema_tokens": record.tool_schema_tokens,
        "tool_decision_ms": record.tool_decision_ms,
        "tool_exec_ms": record.tool_exec_ms,
        "model_resume_ms": record.model_resume_ms,
        "model_calls": record.model_calls,
        "turn_ms": record.turn_ms,
        "page_tokens": record.page_tokens,
        "page_format": record.page_format,
        "input_tokens": record.input_tokens,
        "output_tokens": record.output_tokens,
        "cost_usd": record.cost_usd,
        "error_kind": record.error_kind,
    }


async def _seed(
    store: InMemorySessionStore,
    site_id: str,
    history: list[dict[str, str]],
    summary: str | None,
) -> str:
    # Evaluations are trusted in-process callers: the tenant comes from the site registry.
    tenant_id = load_sites()[site_id].tenant_id
    key = (await store.create(Scope(tenant_id=tenant_id, site_id=site_id))).key
    now = datetime.now(UTC)
    await store.append(key, [SessionMessage(**m, at=now) for m in history])
    if summary:
        # Written earlier, possibly by another model: the turn must rebuild from it.
        seeded = SessionSummary(text=summary, covers_messages=1, source="eval:summary", at=now)
        await store.set_summary(key, seeded, folded=0)
    return key.session_id
