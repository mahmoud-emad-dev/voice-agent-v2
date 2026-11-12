"""A site (tenant) the agent works for, and the profile the agent is told about it.

The profile is configuration, not shop data: name, kind, market, language, tone, what the
assistant can do there and fixed constraints. Catalog, live prices, stock and policy texts
never belong here; they arrive later through tools and retrieval.
"""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

_URL = r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$"
_ORIGIN = r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$"


class CommerceConfig(BaseModel):
    """The site's commerce backend: where it is and which secrets reach it, never the secrets.

    `credentials` names a folder under the deployment's secrets directory holding the files
    `rest-read-consumer-key`, `rest-read-consumer-secret` and `webhook-secret`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Literal["woocommerce"]
    # WordPress's home URL (the public name shoppers use).
    home_url: str = Field(pattern=_URL)
    # Where the server sends requests, when not the home URL (a private address).
    base_url: str | None = Field(default=None, pattern=_URL)
    credentials: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")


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
    # A real commerce backend: its catalog is synchronized into the database, its live terms
    # and cart are the authority. Exclusive with a catalog fixture.
    commerce: CommerceConfig | None = None
    # The core prompt for this site when it is not the deployment's (prompts/<name>.md): a
    # website that is not a shop, such as a help centre.
    prompt: str | None = Field(default=None, pattern=r"^[a-z0-9_]+$")
    # A documentation site served by this deployment under this path (its pages are read
    # from the deployment's docs folder at startup, http.docs_dir).
    docs: str | None = Field(default=None, pattern=r"^/[a-z0-9/_-]*$")
    # Page origins allowed to start a widget visitor for this site (exact scheme://host[:port]).
    # Empty: any page may (demo sites only; a commerce site must name its storefront).
    allowed_origins: list[str] = Field(default=[], max_length=10)

    @model_validator(mode="after")
    def _one_catalog_source(self) -> Self:
        if self.catalog and self.commerce:
            raise ValueError("a site has a catalog fixture or a commerce backend, not both")
        if self.commerce and not self.allowed_origins:
            raise ValueError("a commerce site must list the allowed_origins of its storefront")
        for origin in self.allowed_origins:
            if not _matches(_ORIGIN, origin):
                raise ValueError("allowed_origins holds scheme://host[:port] origins only")
        return self


def _matches(pattern: str, value: str) -> bool:
    return re.fullmatch(pattern, value) is not None
