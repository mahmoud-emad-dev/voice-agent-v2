"""Promptfoo provider: runs a golden case through our TurnService with the configured model.

This evaluates our agent as configured (VAGENT_* settings), not a model in isolation: the
same prompts, context policy, session handling and adapter the service uses. Promptfoo
calls `call_api` once per test. A case's `history` (and `summary`, if any) is loaded into a
fresh server session first, as if those turns had happened; `other_session` becomes another
visitor's session in the same store; `page_context` is passed as untrusted page text. Then
`message` is sent as the next turn.
"""

from datetime import UTC, datetime
from typing import Any

from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.ports import ModelError
from vagent.application.turn_service import PageContext
from vagent.bootstrap import build_model, build_turn_service
from vagent.config import Settings
from vagent.domain.sessions import SessionMessage, SessionSummary
from vagent.domain.turns import TurnRequest

SITE_ID = "demo-perfume"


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

    # A model per call: Promptfoo may run each call on its own event loop.
    model = build_model(settings.model)
    summary_model = build_model(settings.summary_model) if settings.summary_model else None
    try:
        service = build_turn_service(settings, model, summary_model=summary_model, sessions=store)
        result = await service.handle(
            TurnRequest(site_id=site_id, session_id=session_id, message=case_vars["message"]),
            page,
        )
    except ModelError as error:
        return {"error": f"{error.kind}: {error.detail}"}
    finally:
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
        },
    }


async def _seed(
    store: InMemorySessionStore,
    site_id: str,
    history: list[dict[str, str]],
    summary: str | None,
) -> str:
    session_id = (await store.create(site_id)).session_id
    now = datetime.now(UTC)
    await store.append(session_id, [SessionMessage(**m, at=now) for m in history])
    if summary:
        # Written earlier, possibly by another model: the turn must rebuild from it.
        seeded = SessionSummary(text=summary, covers_messages=1, source="eval:summary", at=now)
        await store.set_summary(session_id, seeded, folded=0)
    return session_id
