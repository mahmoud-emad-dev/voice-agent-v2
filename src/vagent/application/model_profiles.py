"""ModelProfile: what the application knows about a configured model.

Identity, limits, capabilities and list price, nothing about how the provider's API works:
request shapes, roles, streaming events and error codes stay in the adapter. The profile
lets the application size the context to the model, price its tokens, record which model
answered and pick a model overlay, without a generic "LLM" interface that hides how
providers differ.
"""

from dataclasses import dataclass
from typing import Literal

from vagent.domain.turns import Usage

# text: the model writes text. audio_transcript: a realtime voice model speaks, and the
# reply text is its own transcript (its output tokens are audio tokens).
OutputKind = Literal["text", "audio_transcript"]
# automatic_prefix: the provider reuses an identical prompt prefix by itself and reports
# cached tokens. unknown: not verified for this model; nothing is assumed.
PromptCaching = Literal["none", "automatic_prefix", "unknown"]


@dataclass(frozen=True)
class Pricing:
    """List price in USD per million tokens."""

    input_per_m: float
    output_per_m: float
    cached_input_per_m: float | None = None  # None: cached tokens billed as normal input

    def cost_usd(self, usage: Usage) -> float:
        cached_price = self.cached_input_per_m
        if cached_price is None:
            cached_price = self.input_per_m
        uncached = usage.input_tokens - usage.cached_input_tokens
        total = (
            uncached * self.input_per_m
            + usage.cached_input_tokens * cached_price
            + usage.output_tokens * self.output_per_m
        )
        return round(total / 1_000_000, 8)


@dataclass(frozen=True)
class ModelProfile:
    route: str  # who serves the model
    protocol: str  # which adapter speaks to it
    model_id: str
    lane: Literal["text", "live"]
    context_window_tokens: int
    max_output_tokens: int
    output: OutputKind
    streaming: bool
    reasoning_effort: str | None
    prompt_caching: PromptCaching
    pricing: Pricing
    # The model is offered the site's tools (set per model in settings, once its adapter
    # speaks the provider's tool protocol). Schema-constrained output is not used yet.
    tools: bool = False
    structured_output: bool = False

    @property
    def id(self) -> str:
        return f"{self.route}:{self.model_id}"

    def input_limit(self) -> int:
        """Input tokens the model can take with room left for a full reply."""
        return self.context_window_tokens - self.max_output_tokens
