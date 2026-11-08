"""A site (tenant) the agent works for, and the profile the agent is told about it.

The profile is configuration, not shop data: name, kind, market, language, tone, what the
assistant can do there and fixed constraints. Catalog, live prices, stock and policy texts
never belong here; they arrive later through tools and retrieval.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Site(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    site_id: str
    # The tenant (customer) that owns the site and every visitor, session and preference on it.
    tenant_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)  # e.g. "online perfume shop"
    country: str = Field(pattern=r"^[A-Z]{2}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    primary_language: Literal["ar", "en"]
    # The Arabic most visitors write, as a hint only: replies follow the visitor's own words.
    dialect: Literal["egyptian", "gulf", "msa"] | None = None
    tone: str = Field(min_length=1, max_length=300)
    capabilities: list[str] = Field(min_length=1, max_length=10)
    constraints: list[str] = Field(default=[], max_length=10)
    # When the model is offered the site's tools: what it can do in addition, and the
    # constraints that replace `constraints` (None: the same constraints).
    tool_capabilities: list[str] = Field(default=[], max_length=10)
    tool_constraints: list[str] | None = Field(default=None, max_length=10)
    # The site's catalog fixture (fixtures/<name>); None: the agent has no shop data here.
    catalog: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")
