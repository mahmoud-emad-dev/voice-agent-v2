"""What the widget needs before the first message: this deployment's notice, and a visitor
token for its site.

POST /api/v1/widget/bootstrap is the one call that takes a site id from the browser: the
site's public id, as the embed snippet names it (data-site). A site that lists its
storefront's origins (every commerce site must) is bootstrapped only from a page of one of
them: the browser's Origin header, which page scripts cannot set, must match exactly. A
page elsewhere cannot start a visitor of that merchant, so it never gets a token to act on
its shop with (D-065 revisited in P7). The server resolves its tenant
from its own registry, keeps the visitor an earlier valid token names (if it still exists)
or creates a new anonymous one, and answers a signed token for that scope. Every later call
uses the token, so its site and visitor can no longer be changed by the browser.

DELETE /api/v1/widget/visitor deletes the visitor the token names, with everything it owns
(conversations, messages, preferences): the visitor's "delete my data". The token then
stops working; the next page load starts a new visitor.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from vagent.adapters.inbound.http.limits import limit_bootstrap
from vagent.adapters.inbound.http.visitor import VisitorScope
from vagent.adapters.inbound.http.voice import voice_lane
from vagent.application.identity import InvalidToken, VisitorTokens
from vagent.application.ports import VisitorStore
from vagent.domain.delegation import VoiceExecutionMode
from vagent.domain.sessions import Scope
from vagent.domain.sites import Greeting, Site, WidgetTheme, WidgetView

router = APIRouter(prefix="/api/v1/widget", tags=["widget"])


class WidgetConfig(BaseModel):
    # Days visitor text is kept, when this deployment keeps it (the widget then tells the
    # visitor before they write); null when it does not.
    visitor_text_days: int | None
    # The release's widget files are at /widget/v/<asset_version>/ (main.ReleaseFiles); null
    # when this process does not serve the widget.
    asset_version: str | None = None


@router.get("/config")
async def widget_config(request: Request, response: Response) -> WidgetConfig:
    obs = request.app.state.settings.observability
    # Read by the loader on every page load: never cached, or a release would wait for it.
    response.headers["Cache-Control"] = "no-store"
    return WidgetConfig(
        visitor_text_days=obs.retention_days if obs.trace_visitor_content else None,
        asset_version=request.app.state.widget_version,
    )


class BootstrapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    # The token this browser kept for the site, if any: the same visitor continues.
    token: str | None = Field(default=None, max_length=1024)


class VisitorToken(BaseModel):
    token: str
    expires_at: int  # unix seconds; a later bootstrap renews it
    # The site's shop, when it has one: the widget then sends the storefront's cart token
    # with its calls (docs/adr/0009-shop-cart.md).
    shop: Literal["woocommerce"] | None = None
    # Whether the widget offers voice: the site has a voice profile and this deployment can
    # start one of its lanes.
    voice: bool = False
    voice_beta: bool = False  # the microphone carries a "Beta" label
    # How the widget reaches voice: the voice socket, or WebRTC through LiveKit.
    voice_transport: Literal["socket", "livekit"] = "socket"
    # The voice's language (BCP-47), for the browser's live caption while the visitor speaks.
    voice_language: str | None = None
    # The execution mode a voice connection gets here, only on a demonstration deployment
    # (execution.demo): the widget then offers the modes and shows which path served.
    voice_mode: VoiceExecutionMode | None = None
    # The site's opening words (domain/sites.py Greeting) and whether this visitor was seen
    # before (a kept token), for the returning line.
    greeting: Greeting | None = None
    returning: bool = False
    site_name: str = ""  # shown on the widget's welcome card
    # The same, per language (the widget shows the one of its language, else site_name).
    site_name_ar: str | None = None
    site_name_en: str | None = None
    # The views a visitor can reach on this site (domain/sites.py Site.views).
    views: list[WidgetView] = []
    checkout: Literal["guided", "host"] = "guided"  # domain/sites.py Site.checkout
    # This server reads the guided checkout's state in the page (PageState.checkout): the
    # widget sends it only then, so a newer widget never trips an older server's validation.
    page_checkout: bool = True
    # The widget's language until the visitor picks one with its switch (the site's own).
    language: Literal["ar", "en"] = "ar"
    theme: WidgetTheme | None = None  # the site's colours, type and side for the widget


@router.post(
    "/bootstrap",
    responses={
        403: {"description": "page origin not allowed for this site"},
        404: {"description": "unknown site"},
        429: {"description": "see Retry-After"},
    },
)
async def bootstrap(body: BootstrapRequest, request: Request, response: Response) -> VisitorToken:
    limit_bootstrap(request)
    sites: dict[str, Site] = request.app.state.sites
    tokens: VisitorTokens = request.app.state.tokens
    visitors: VisitorStore = request.app.state.visitors
    site = sites.get(body.site_id)
    if site is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "unknown_site"})
    if site.allowed_origins and request.headers.get("origin") not in site.allowed_origins:
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "origin_not_allowed"})
    scope = await _returning(body.token, site, tokens, visitors)
    returning = scope is not None
    if scope is None:
        scope = await visitors.create(site.tenant_id, site.site_id)
    issued = tokens.issue(scope)
    response.headers["Cache-Control"] = "no-store"
    shop = site.commerce.provider if site.commerce else None
    voice = voice_lane(site, request.app.state) is not None
    beta = voice and site.voice is not None and site.voice.beta
    execution = request.app.state.settings.execution
    transport = "livekit" if request.app.state.settings.livekit.ready else "socket"
    return VisitorToken(
        token=issued.token,
        expires_at=issued.expires_at,
        shop=shop,
        voice=voice,
        voice_beta=beta,
        voice_transport=transport,
        voice_language=site.voice.language_code if voice and site.voice else None,
        voice_mode=execution.voice_mode if voice and execution.demo else None,
        greeting=site.greeting,
        returning=returning,
        site_name=site.name,
        site_name_ar=site.name_ar,
        site_name_en=site.name_en,
        views=site.views,
        checkout=site.checkout,
        language=site.primary_language,
        theme=site.theme,
    )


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


@router.delete(
    "/visitor",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: {"description": "no valid visitor token"}},
)
async def delete_visitor(scope: VisitorScope, request: Request) -> None:
    visitors: VisitorStore = request.app.state.visitors
    # Already gone (a second click, another tab) is the same outcome: nothing is kept.
    await visitors.delete(scope)
    request.app.state.turn_ledger.forget_visitor(scope)
