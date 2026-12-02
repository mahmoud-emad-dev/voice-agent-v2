"""Specialists: delegated execution units for a narrow, harder kind of work.

A role (domain/roles.py) is a slice of the single agent's context, chosen for an ordinary
turn. A specialist is asked on purpose: it gets evidence loaded before it starts, its own
instructions and tool surface, more tool rounds, and may be given a stronger model. It has no
authority a role lacks: the same ToolRunner, workflows and confirmations serve it.

Another specialist is a profile here, its prompt file, and its name on the sites that use it.
"""

from dataclasses import dataclass
from typing import Literal

from vagent.domain.delegation import Capability
from vagent.domain.roles import ModelTier, RoleName

SpecialistName = Literal["support_returns"]


@dataclass(frozen=True)
class SpecialistProfile:
    name: SpecialistName
    purpose: str
    prompt: str  # prompts/<name>.md
    capabilities: frozenset[Capability]  # the delegated work it takes
    tools: frozenset[str]
    role: RoleName  # the role whose work it deepens; that role serves the site without it
    # Policy topics read into its context before the model runs (those the shop has).
    evidence_topics: tuple[str, ...] = ()
    max_tool_rounds: int = 4
    model_tier: ModelTier = "cheap"
    # The tier a failed or doubtful first attempt may be repeated on; None: never.
    escalation_tier: ModelTier | None = "strong"


SUPPORT_RETURNS = SpecialistProfile(
    name="support_returns",
    purpose="return eligibility, order problems, and policy read together with an order",
    prompt="specialist_returns_v1",
    capabilities=frozenset({"orders", "returns"}),
    tools=frozenset(
        {"get_policy", "lookup_order", "check_return", "request_return", "get_product"}
    ),
    role="support",
    evidence_topics=("returns", "warranty"),
)

SPECIALISTS: dict[SpecialistName, SpecialistProfile] = {s.name: s for s in (SUPPORT_RETURNS,)}


def specialist_for(
    capability: Capability, offered: list[SpecialistName]
) -> SpecialistProfile | None:
    """The first of a site's specialists that takes this kind of work."""
    return next(
        (SPECIALISTS[n] for n in offered if capability in SPECIALISTS[n].capabilities), None
    )
