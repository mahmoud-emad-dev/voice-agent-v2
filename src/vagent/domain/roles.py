"""Roles: which slice of the agent's context answers a turn.

A role is a context slice, not an agent: a smaller core prompt, the subset of the site's
tools that job needs, and a model tier. The same TurnService, session, authority and tools
serve every role; only what the model is shown changes. `general` is the single agent every
site had before roles: the site's full prompt and every tool it serves.

Sales and support are the first two profiles, not a fixed pair. Another one is a profile here,
its prompt file, its cues in application/routing.py and its name on the sites that use it;
TurnService, tools and authority do not change.
"""

from dataclasses import dataclass
from typing import Literal

from vagent.domain.ui_commands import QUICK_VIEW_COMMAND_TYPES

RoleName = Literal["general", "sales", "support"]
# cheap: the deployment's default model. strong: a stronger one, when configured
# (settings strong_model). A tier changes the model, never what it is allowed to do.
ModelTier = Literal["cheap", "strong"]


@dataclass(frozen=True)
class RoleProfile:
    name: RoleName
    # The core prompt (prompts/<name>.md); None: the site's own core prompt.
    prompt: str | None
    # The tools the role may be offered (a subset of what the site serves); None: all of them.
    tools: frozenset[str] | None
    model_tier: ModelTier = "cheap"


GENERAL = RoleProfile(name="general", prompt=None, tools=None)

# Commerce roles. Both keep the cart and policy reads: a shopper asks about delivery while
# choosing, and a support question often starts from what is in the cart. Both may show the
# page they talk about (open_page changes nothing).
SALES = RoleProfile(
    name="sales",
    prompt="sales_v1",
    tools=frozenset(
        {
            "search_products",
            "get_product",
            "get_policy",
            "get_cart",
            "propose_add_to_cart",
            "confirm_add_to_cart",
            "edit_cart",
            "review_order",
            "fill_checkout",
            "confirm_order",
            "open_page",
            *QUICK_VIEW_COMMAND_TYPES,
            "compare_products",
            "focus_criterion",
            "next_comparison_criterion",
            "previous_comparison_criterion",
            "filter_comparison",
            "close_comparison",
            "remember_preference",
            "forget_preference",
        }
    ),
)
SUPPORT = RoleProfile(
    name="support",
    prompt="support_v1",
    tools=frozenset(
        {
            "get_policy",
            "get_cart",
            "get_product",
            "open_page",
            "lookup_order",
            "check_return",
            "request_return",
        }
    ),
)

ROLES: dict[RoleName, RoleProfile] = {r.name: r for r in (GENERAL, SALES, SUPPORT)}
