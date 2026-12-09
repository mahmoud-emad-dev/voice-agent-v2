"""ExecutionPolicy: which path serves a piece of voice work, and why.

One place decides; everything it reads is a fact the application holds: the deployment's
mode, what the site's tools need, the kind of work asked for, the visitor's own words, and
how the last attempt went. No model is asked and there is no complexity score. Each decision
names its reason, which the records keep.

Two moments:
- `surface`, when a voice connection opens: which tools the realtime model calls itself and
  which kinds of work it must delegate. direct: all tools, no delegation. hybrid: no tools,
  everything delegated. auto: quick tools stay direct; work that waits on the shop's order
  system, prepares a durable workflow or has a specialist is delegated.
- `decide`, for each delegated task: an ordinary role, a specialist, or the specialist on the
  stronger model.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from vagent.application.tools.spec import ToolSpec
from vagent.domain.delegation import Capability, ExecutionPath, VoiceExecutionMode
from vagent.domain.roles import ROLES, ModelTier, RoleName, RoleProfile
from vagent.domain.specialists import SpecialistName, SpecialistProfile, specialist_for
from vagent.domain.ui_commands import COMPARISON_COMMAND_TYPES, QUICK_VIEW_COMMAND_TYPES

EscalationMode = Literal["off", "auto", "always"]

# The tools behind each kind of work: a site offers the kinds it has a tool for.
CAPABILITY_TOOLS: dict[Capability, frozenset[str]] = {
    "products": frozenset(
        {
            "search_products",
            "get_product",
            "get_cart",
            "propose_add_to_cart",
            "confirm_add_to_cart",
            "edit_cart",
            "review_order",
            "fill_checkout",
            "confirm_order",
            "open_page",
            *QUICK_VIEW_COMMAND_TYPES,
            *COMPARISON_COMMAND_TYPES,
            "compare_products",
        }
    ),
    "policies": frozenset({"get_policy"}),
    "orders": frozenset({"lookup_order"}),
    "returns": frozenset({"check_return", "request_return"}),
    "help": frozenset({"search_docs", "show_docs_section"}),
}
# The role whose work each kind is; absent: the single agent's.
CAPABILITY_ROLES: dict[Capability, RoleName] = {
    "products": "sales",
    "policies": "support",
    "orders": "support",
    "returns": "support",
}


@dataclass(frozen=True)
class Surface:
    """What one voice connection's model is given."""

    mode: VoiceExecutionMode  # as configured or asked for
    direct_tools: frozenset[str] | None  # None: every tool the site serves
    delegated: tuple[Capability, ...]  # empty: no delegation, the connection is direct
    reason: str


DIRECT = Surface("direct", None, (), "mode:direct")


@dataclass(frozen=True)
class Decision:
    path: ExecutionPath
    role: RoleProfile
    specialist: SpecialistProfile | None
    tier: ModelTier
    reason: str
    escalation: str | None = None


@dataclass(frozen=True)
class ExecutionPolicy:
    mode: VoiceExecutionMode = "direct"
    specialists: bool = True
    escalation: EscalationMode = "auto"
    strong_available: bool = False
    # A tool allowed to take longer than this waits on a slow backend: auto delegates it.
    direct_max_tool_s: float = 2.0
    deadline_s: float = 20.0
    tool_timeout_s: float = 10.0  # how long delegated work waits for one slow tool
    filler_after_s: float = 1.2

    def surface(
        self,
        tools: Sequence[ToolSpec],
        specialists: Sequence[SpecialistName],
        mode: VoiceExecutionMode | None = None,
    ) -> Surface:
        """`tools`: those the site can serve. `mode`: a session's own choice, where the
        deployment lets one be made."""
        mode = mode or self.mode
        served = {spec.name for spec in tools}
        kinds = [kind for kind, names in CAPABILITY_TOOLS.items() if names & served]
        if mode == "direct":
            return Surface(mode, None, (), "mode:direct")
        if not kinds:
            return Surface(mode, None, (), "no_tools_to_delegate")
        if mode == "hybrid":
            return Surface(mode, frozenset(), (*kinds, "other"), "mode:hybrid")
        offered = list(specialists) if self.specialists else []
        slow = {spec.name for spec in tools if spec.timeout_s > self.direct_max_tool_s}
        delegated = tuple(
            kind
            for kind in kinds
            if CAPABILITY_TOOLS[kind] & slow or specialist_for(kind, offered) is not None
        )
        if not delegated:
            return Surface(mode, None, (), "auto:every_tool_is_quick")
        behind = frozenset[str]().union(*(CAPABILITY_TOOLS[kind] for kind in delegated))
        return Surface(mode, frozenset(served - behind), delegated, "auto:slow_or_specialist_work")

    def decide(
        self,
        capability: Capability,
        *,
        roles: Sequence[RoleName],
        specialists: Sequence[SpecialistName],
        words_role: RoleName | None = None,
        failed_before: bool = False,
    ) -> Decision:
        """The path of a delegated task. `words_role`: the role the visitor's own words name
        by rule (application/routing.py), None when they name none. `failed_before`: this
        kind of work already failed in this conversation."""
        wanted = CAPABILITY_ROLES.get(capability, "general")
        reason = f"capability:{capability}"
        if words_role in ("sales", "support") and wanted != "general" and words_role != wanted:
            # The front and the visitor's words disagree: the single agent serves either.
            wanted, reason = "general", f"words_say:{words_role}"
        role = ROLES[wanted if wanted in roles else "general"]
        offered = list(specialists) if self.specialists else []
        specialist = None if reason.startswith("words_say") else specialist_for(capability, offered)
        if specialist is None:
            return Decision("hybrid_role", role, None, role.model_tier, reason)
        first = Decision("hybrid_specialist", role, specialist, specialist.model_tier, reason)
        if self.escalation == "always":
            return self.escalate(first, "forced") or first
        if failed_before:
            return self.escalate(first, "failed_earlier") or first
        return first

    def escalate(self, decision: Decision, why: str) -> Decision | None:
        """The same specialist on its stronger tier, or None: already there, no such model
        here, or switched off. Only the model changes: tools and authority stay."""
        specialist = decision.specialist
        if (
            self.escalation == "off"
            or not self.strong_available
            or specialist is None
            or specialist.escalation_tier != "strong"
            or decision.tier == "strong"
        ):
            return None
        return Decision(
            "hybrid_specialist_strong_model",
            decision.role,
            specialist,
            "strong",
            decision.reason,
            why,
        )
