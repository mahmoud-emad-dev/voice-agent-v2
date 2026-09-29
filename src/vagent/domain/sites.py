"""A site (tenant) the agent works for.

P1 knows only a site's name and kind; catalog, policies and settings arrive in later phases.
"""

from pydantic import BaseModel, ConfigDict, Field


class Site(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    site_id: str
    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)  # e.g. "online perfume shop"
