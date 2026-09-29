"""Promptfoo provider: runs a golden case through our TurnService with the configured model.

This evaluates our agent as configured (VAGENT_* settings), not a model in isolation: the
same prompt file, history policy and adapter the service uses. Promptfoo calls `call_api`
once per test; the case's `history` and `message` come from the test vars.
"""

from typing import Any

from vagent.application.ports import ModelError
from vagent.bootstrap import build_model, build_turn_service
from vagent.config import Settings
from vagent.domain.turns import TurnRequest

SITE_ID = "demo-perfume"


async def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    case_vars = context["vars"]
    settings = Settings()
    # A model per call: Promptfoo may run each call on its own event loop.
    model = build_model(settings.model)
    try:
        service = build_turn_service(settings, model)
        result = await service.handle(
            TurnRequest(
                site_id=case_vars.get("site_id", SITE_ID),
                message=case_vars["message"],
                history=case_vars.get("history") or [],
            )
        )
    except ModelError as error:
        return {"error": f"{error.kind}: {error.detail}"}
    finally:
        await model.aclose()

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
            "history_used": result.history_used,
        },
    }
