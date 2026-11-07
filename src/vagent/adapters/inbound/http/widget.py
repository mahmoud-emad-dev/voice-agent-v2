"""What the widget needs before the first message: this deployment's notice, and a visitor
token for its site.

POST /api/v1/widget/bootstrap is the one call that takes a site id from the browser: the
site's public id, as the embed snippet names it (data-site). The server resolves its tenant
from its own registry, keeps the visitor an earlier valid token names (if it still exists)
or creates a new anonymous one, and answers a signed token for that scope. Every later call
uses the token, so its site and visitor can no longer be changed by the browser.
"""

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from vagent.adapters.inbound.http.limits import limit_bootstrap
from vagent.application.identity import InvalidToken, VisitorTokens
from vagent.application.ports import VisitorStore
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site

router = APIRouter(prefix="/api/v1/widget", tags=["widget"])


class WidgetConfig(BaseModel):
    # Days visitor text is kept, when this deployment keeps it (the widget then tells the
    # visitor before they write); null when it does not.
    visitor_text_days: int | None


@router.get("/config")
async def widget_config(request: Request) -> WidgetConfig:
    obs = request.app.state.settings.observability
    return WidgetConfig(visitor_text_days=obs.retention_days if obs.trace_visitor_content else None)


class BootstrapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    # The token this browser kept for the site, if any: the same visitor continues.
    token: str | None = Field(default=None, max_length=1024)


class VisitorToken(BaseModel):
    token: str
    expires_at: int  # unix seconds; a later bootstrap renews it


@router.post(
    "/bootstrap",
    responses={404: {"description": "unknown site"}, 429: {"description": "see Retry-After"}},
)
async def bootstrap(body: BootstrapRequest, request: Request, response: Response) -> VisitorToken:
    limit_bootstrap(request)
    sites: dict[str, Site] = request.app.state.sites
    tokens: VisitorTokens = request.app.state.tokens
    visitors: VisitorStore = request.app.state.visitors
    site = sites.get(body.site_id)
    if site is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_site"})
    scope = await _returning(body.token, site, tokens, visitors)
    if scope is None:
        scope = await visitors.create(site.tenant_id, site.site_id)
    issued = tokens.issue(scope)
    response.headers["Cache-Control"] = "no-store"
    return VisitorToken(token=issued.token, expires_at=issued.expires_at)


async def _returning(
    token: str | None, site: Site, tokens: VisitorTokens, visitors: VisitorStore
) -> Scope | None:
    """The visitor of a valid earlier token for this same site, if it still exists."""
    if not token:
        return None
    try:
        scope = tokens.verify(token)
    except InvalidToken:
        return None
    if (scope.tenant_id, scope.site_id) != (site.tenant_id, site.site_id):
        return None
    return scope if await visitors.touch(scope) else None
