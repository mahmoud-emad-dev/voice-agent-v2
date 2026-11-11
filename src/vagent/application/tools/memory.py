"""Memory tools: remember or forget one of the visitor's preferences.

The model decides when a preference is worth keeping; code decides what it counts as. A
preference is "stated" only when the quote the model passes is in the visitor's own message
this turn and contains the value; otherwise it is the model's inference, kept only if the
deployment allows it.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.memory import VALUE_PATTERN, PreferenceKey


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RememberPreferenceArgs(_Args):
    key: PreferenceKey = Field(
        description=(
            "brand: a brand they prefer; avoid: something they do not want; budget: their "
            "price limit; category, style, size, language: what they usually look for"
        )
    )
    value: str = Field(
        pattern=VALUE_PATTERN,
        description="short, in the visitor's own words from the quote, e.g. 'Apple', '3000'",
    )
    quote: str = Field(
        max_length=200,
        description="the visitor's own words in this message that state it, copied exactly",
    )
    confidence: float = Field(
        default=1.0, ge=0, le=1, description="only for a preference you inferred"
    )


class RememberResult(BaseModel):
    status: Literal["remembered", "kept_explicit", "not_stored"]
    stated_by_visitor: bool
    note: str


async def remember_preference(args: RememberPreferenceArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.memory is not None  # the runner checks `requires`
    done = await ctx.memory.remember(args.key, args.value, args.quote, args.confidence)
    notes = {
        "remembered": "kept for their next visits",
        "kept_explicit": "they stated something else for this before; that stays",
        "not_stored": "not stored: they did not say it themselves",
    }
    return ToolOutput(
        RememberResult(
            status=done.status, stated_by_visitor=done.kind == "explicit", note=notes[done.status]
        )
    )


class ForgetPreferenceArgs(_Args):
    key: PreferenceKey


class ForgetResult(BaseModel):
    status: Literal["forgotten", "not_found"]


async def forget_preference(args: ForgetPreferenceArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.memory is not None
    gone = await ctx.memory.forget(args.key)
    return ToolOutput(ForgetResult(status="forgotten" if gone else "not_found"))


MEMORY_TOOLS = ToolRegistry(
    (
        ToolSpec(
            name="remember_preference",
            description=(
                "Keep one lasting preference the visitor states about themselves (a brand "
                "they like, something to avoid, their budget, their size), so later visits "
                "can use it. Only for lasting preferences, not for this search alone; never "
                "for personal details (names, contacts, health)."
            ),
            args=RememberPreferenceArgs,
            authority="memory",
            group="memory",
            handler=remember_preference,
            requires=frozenset({"visitor_memory", "catalog"}),  # shopping preferences
        ),
        ToolSpec(
            name="forget_preference",
            description="Delete a remembered preference when the visitor asks you to forget it.",
            args=ForgetPreferenceArgs,
            authority="memory",
            group="memory",
            handler=forget_preference,
            requires=frozenset({"visitor_memory", "catalog"}),  # shopping preferences
        ),
    )
)
