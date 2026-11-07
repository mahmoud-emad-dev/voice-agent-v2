"""The visitor behind a widget call: verified from its bearer token, never read from a body.

Every turn, page-command ack and cart confirmation carries `Authorization: Bearer <visitor
token>` (from POST /api/v1/widget/bootstrap). The token's signature, expiry and site are
checked here, and its tenant must still own the site in this server's registry; the call
then acts in that scope only. Failures are 401 with one code, so a caller learns nothing
about other tenants or sites.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from vagent.application.identity import InvalidToken, VisitorTokens
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site

_UNAUTHORIZED = {"WWW-Authenticate": "Bearer"}


def unauthorized(code: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, {"code": code}, headers=_UNAUTHORIZED)


def visitor_scope(request: Request) -> Scope:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise unauthorized("invalid_token")
    tokens: VisitorTokens = request.app.state.tokens
    sites: dict[str, Site] = request.app.state.sites
    try:
        scope = tokens.verify(token.strip())
    except InvalidToken as error:
        raise unauthorized("invalid_token") from error
    site = sites.get(scope.site_id)
    if site is None or site.tenant_id != scope.tenant_id:
        raise unauthorized("invalid_token")
    return scope


VisitorScope = Annotated[Scope, Depends(visitor_scope)]
