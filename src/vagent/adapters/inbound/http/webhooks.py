"""POST /api/v1/webhooks/woocommerce/{site_id}: a store tells us a product changed.

Trust: the body is signed by the store with the site's webhook secret (X-WC-Webhook-Signature
= base64 HMAC-SHA256 of the raw body); anything else is refused before it is parsed. Even a
signed body is only a hint: it names the product, and the processor reads that product
again from the store's REST API. A delivery id seen before is acknowledged and not stored
again (the store retries deliveries it thinks failed).

The answer is 202 as soon as the delivery is in the inbox; processing happens after it.
WooCommerce disables a webhook after more than five failed deliveries in a row, so anything
we cannot use but was signed (another topic) is acknowledged too.
"""

import base64
import hashlib
import hmac
import json
import re

import structlog
from fastapi import APIRouter, HTTPException, Request, Response, status

from vagent.application.catalog_sync import InboxProcessor
from vagent.application.ports import CatalogStore
from vagent.domain.sessions import Scope
from vagent.domain.sites import Site

logger = structlog.stdlib.get_logger("vagent.webhooks")
router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])

_DELIVERY = re.compile(r"^[A-Za-z0-9-]{1,64}$")
# Sent once when the webhook is saved, unsigned: carries nothing we act on.
_PING = re.compile(rb"^webhook_id=[0-9]{1,20}$")
_TOPICS = {"product.created", "product.updated", "product.deleted", "product.restored"}


def signed(body: bytes, secret: bytes, signature: str) -> bool:
    expected = base64.b64encode(hmac.new(secret, body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, signature)


async def _body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE)
    return bytes(body)


@router.post(
    "/woocommerce/{site_id}",
    status_code=status.HTTP_202_ACCEPTED,
    responses={401: {"description": "bad signature"}, 404: {"description": "no such webhook"}},
)
async def woocommerce(site_id: str, request: Request) -> Response:
    secrets: dict[str, bytes] = request.app.state.webhook_secrets
    secret = secrets.get(site_id)
    if secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    body = await _body(request, request.app.state.settings.commerce.webhook_max_bytes)
    signature = request.headers.get("x-wc-webhook-signature")
    if signature is None and _PING.match(body):
        return Response(status_code=status.HTTP_200_OK)
    if signature is None or not signed(body, secret, signature):
        logger.warning("webhook refused", site_id=site_id, reason="signature")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    topic = request.headers.get("x-wc-webhook-topic", "")
    delivery = request.headers.get("x-wc-webhook-delivery-id", "")
    if topic not in _TOPICS:
        logger.info("webhook ignored", site_id=site_id, topic=topic[:40])
        return Response(status_code=status.HTTP_202_ACCEPTED)
    try:
        resource = json.loads(body)["id"]
    except ValueError, KeyError, TypeError:
        resource = None
    if not _DELIVERY.match(delivery) or not isinstance(resource, int) or resource <= 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)
    site: Site = request.app.state.sites[site_id]
    store: CatalogStore = request.app.state.catalog_store
    scope = Scope(tenant_id=site.tenant_id, site_id=site_id)
    new = await store.receive(scope, delivery, topic, str(resource))
    logger.info("webhook received", site_id=site_id, topic=topic, duplicate=not new)
    if new:
        processor: InboxProcessor = request.app.state.inbox
        processor.nudge(site_id)
    return Response(status_code=status.HTTP_202_ACCEPTED)
