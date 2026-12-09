"""WooCommerce: the Store API for shopper-facing truth, the REST API (v3) for catalog sync.

Which API serves what (docs/adr/0007-woocommerce.md):
- Store API (`/wp-json/wc/store/v1`, unauthenticated, shopper-facing): live offers (the price
  and availability a shopper is charged), the shopper's cart, addressed by its Cart-Token
  (a header; no cookie, no nonce), and a guest's order read with Woo's own proof (order
  key + billing email). REST API keys do not authenticate it, and none are sent to it.
- REST API v3 (`/wp-json/wc/v3`, server-to-server, a read-only key): the catalog sync, which
  needs unpublished products, stock quantities and modification dates.

Transport: the agent may reach the store by a private address while WordPress's home URL is
its public HTTPS name; the Host header then names the home URL's host. The REST API takes
Basic auth only over HTTPS; over plain HTTP it takes one-legged OAuth 1.0a (the secret never
crosses the wire), signed over the home URL's host and path with the scheme of the request
as WordPress received it (WC_REST_Authentication::check_oauth_signature).

Failures: reads retry (timeouts, connection failures, 5xx, a 429 with a short Retry-After)
up to `retries` more times with a short backoff. The one effect, add-to-cart, never retries:
if it was sent and no answer came, or the store applied it and its reply cannot be read, the
outcome is unknown (EffectOutcomeUnknown) and the caller reads the cart back. Nothing secret
is logged: no keys, Cart-Tokens, order keys, emails, query strings or bodies; a request is
logged as its path template and status.
"""

import asyncio
import base64
import hashlib
import hmac
import html
import json
import random
import re
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any
from urllib.parse import quote, urlsplit

import httpx2
import structlog

from vagent.domain.checkout import (
    PLACE_ORDER_S,
    Address,
    CartOp,
    CheckoutLine,
    CheckoutView,
    Coupon,
    ShippingRate,
    Totals,
)
from vagent.domain.checkout import (
    cart_id as _cart_id,
)
from vagent.domain.commerce import (
    CommerceError,
    EffectOutcomeUnknown,
    ItemRef,
    LiveOffer,
    OrderItem,
    OrderProof,
    OrderView,
    ProviderCart,
    ProviderCartLine,
    ReturnReason,
    ReturnReceipt,
    StockStatus,
    SyncedCategory,
    SyncedProduct,
    SyncedVariant,
)

logger = structlog.stdlib.get_logger("vagent.woo")

STORE = "/wp-json/wc/store/v1"
CHECKOUT_S = PLACE_ORDER_S  # under the store's own 60 s read limit
REST = "/wp-json/wc/v3"
PAGE_SIZE = 100  # the most either API returns per page
MAX_RETRY_AFTER_S = 1.0  # a longer pause asked for by a 429 fails the read instead
# Woo's own "no limit" on add_to_cart.maximum is a large number, not null.
NO_LIMIT = 9999


@dataclass(frozen=True)
class WooConnection:
    """How to reach one store. Secrets arrive already resolved from their references."""

    base_url: str  # where requests go, e.g. the private address
    home_url: str  # WordPress's home URL (public name): OAuth signing base, Host header
    consumer_key: str = field(repr=False)
    consumer_secret: str = field(repr=False)
    timeout_s: float = 3.0
    retries: int = 2  # extra attempts for reads (sync); the live path passes its own


class WooClient:
    """HTTP to one store: retries, auth and error mapping. No business meaning."""

    def __init__(
        self, connection: WooConnection, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._c = connection
        home = urlsplit(connection.home_url)
        headers = {"Accept": "application/json", "User-Agent": "vagent"}
        if urlsplit(connection.base_url).netloc != home.netloc:
            headers["Host"] = home.netloc
        scheme = urlsplit(connection.base_url).scheme
        self._basic = scheme == "https"
        # WooCommerce rebuilds the signed URL as get_home_url(path) with the scheme of the
        # request it received (http on the private hop), not the home URL's own scheme.
        self._signing_base = f"{scheme}://{home.netloc}{home.path.rstrip('/')}"
        self._http = httpx2.AsyncClient(
            base_url=connection.base_url.rstrip("/"),
            # One client serves every shopper of the site: it must never carry one shopper's
            # store cookies (cart hash, session) into another's request.
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            timeout=connection.timeout_s,
            transport=transport,
            headers=headers,
            follow_redirects=False,
            auth=httpx2.BasicAuth(connection.consumer_key, connection.consumer_secret)
            if self._basic
            else None,
        )
        self.requests = 0  # requests sent (retries included), for sync-run counts

    async def aclose(self) -> None:
        await self._http.aclose()

    async def rest(self, resource: str, params: Mapping[str, str] | None = None) -> httpx2.Response:
        """GET a REST v3 resource (authenticated). 200 and 404 return; anything else raises."""
        path = REST + resource

        def query() -> dict[str, str]:  # a fresh nonce and timestamp per attempt
            if self._basic:
                return dict(params or {})
            return {**dict(params or {}), **self._oauth("GET", path, params or {})}

        return await self._read("GET", path, query, retries=self._c.retries)

    async def address_rules(self) -> dict[str, Any] | None:
        """The store's address rules per country, as its own pages publish them for the
        checkout form (WooCommerce's `wc_address_i18n_params.locale`, after the shop's
        filters); None when they cannot be read."""
        started = time.perf_counter()
        try:
            response = await self._http.get("/cart/", headers={"Accept": "text/html"})
            self.requests += 1
            self._log("/cart/", response.status_code, started)
            found = _ADDRESS_RULES.search(response.text) if response.status_code == 200 else None
            if found is None:
                return None
            rules = json.loads(json.loads(found.group(1))["locale"])
        except (httpx2.HTTPError, ValueError, KeyError, TypeError) as error:
            self._log("/cart/", None, started, type(error).__name__)
            return None
        return rules if isinstance(rules, dict) else None

    async def store(
        self,
        method: str,
        resource: str,
        *,
        params: Mapping[str, str] | None = None,
        json: Any = None,
        cart_token: str | None = None,
        retries: int | None = None,
    ) -> httpx2.Response:
        """A Store API read (unauthenticated): 2xx and 4xx return, the rest raise."""
        headers = {"Cart-Token": cart_token} if cart_token else {}
        return await self._read(
            method,
            STORE + resource,
            lambda: dict(params or {}),
            retries=self._c.retries if retries is None else retries,
            json=json,
            headers=headers,
            accept_4xx=True,
        )

    async def store_effect(
        self, resource: str, json: Any, cart_token: str, read_s: float | None = None
    ) -> httpx2.Response:
        """One Store API POST that changes state: sent once, never retried."""
        path = STORE + resource
        started = time.perf_counter()
        try:
            response = await self._http.post(
                path,
                json=json,
                headers={"Cart-Token": cart_token},
                timeout=read_s or httpx2.USE_CLIENT_DEFAULT,
            )
        except (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout) as error:
            # Never reached the store: nothing can have happened.
            self._log(path, None, started, type(error).__name__)
            raise CommerceError("unavailable", type(error).__name__) from error
        except httpx2.TransportError as error:
            # Sent (or partly sent) without an answer: the store may have applied it.
            self._log(path, None, started, type(error).__name__)
            raise EffectOutcomeUnknown(type(error).__name__) from error
        finally:
            self.requests += 1
        self._log(path, response.status_code, started)
        if response.status_code >= 500:
            # A server error after the request arrived can follow a partial write.
            raise EffectOutcomeUnknown(f"status {response.status_code}")
        return response

    async def _read(
        self,
        method: str,
        path: str,
        query: Any,
        *,
        retries: int,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
        accept_4xx: bool = False,
    ) -> httpx2.Response:
        failure = ""
        for attempt in range(retries + 1):
            pause = 0.2 * (2**attempt) + random.random() * 0.1
            started = time.perf_counter()
            self.requests += 1
            try:
                response = await self._http.request(
                    method, path, params=query(), json=json, headers=headers
                )
            except httpx2.TransportError as error:
                failure = type(error).__name__
                self._log(path, None, started, failure)
            else:
                status = response.status_code
                self._log(path, status, started)
                failure = f"status {status}"
                if status == 429:
                    pause = _retry_after(response)
                    if pause > MAX_RETRY_AFTER_S:
                        break
                elif status >= 500:
                    pass  # retried below
                elif status in (401, 403) and not accept_4xx:
                    raise CommerceError("unauthorized", failure, status=status)
                elif status < 300 or status == 404 or accept_4xx:
                    return response
                else:
                    raise CommerceError("rejected", failure, status=status)
            if attempt < retries:
                await asyncio.sleep(pause)
        raise CommerceError("unavailable", failure)

    def _oauth(self, method: str, path: str, query: Mapping[str, str]) -> dict[str, str]:
        params = {
            **query,
            "oauth_consumer_key": self._c.consumer_key,
            "oauth_nonce": secrets.token_hex(16),
            "oauth_signature_method": "HMAC-SHA256",
            "oauth_timestamp": str(int(time.time())),
        }
        # WooCommerce sorts the raw keys, encodes each pair, then encodes the joined
        # "k=v" pairs again (WC_REST_Authentication::check_oauth_signature).
        pairs = [f"{_encode(k)}={_encode(params[k])}" for k in sorted(params)]
        base = "&".join(
            (
                method,
                _encode(self._signing_base + path),
                "%26".join(_encode(pair) for pair in pairs),
            )
        )
        key = f"{self._c.consumer_secret}&".encode()
        digest = hmac.new(key, base.encode(), hashlib.sha256).digest()
        oauth = {k: v for k, v in params.items() if k.startswith("oauth_")}
        return {**oauth, "oauth_signature": base64.b64encode(digest).decode()}

    @staticmethod
    def _log(path: str, status: int | None, started: float, error: str | None = None) -> None:
        # The path template only: ids, query strings and bodies stay out of the log.
        template = "/".join("{id}" if part.isdigit() else part for part in path.split("/"))
        logger.info(
            "woo.request",
            path=template,
            status=status,
            error=error,
            ms=round((time.perf_counter() - started) * 1000, 1),
        )


_ADDRESS_RULES = re.compile(r"wc_address_i18n_params\s*=\s*(\{.*?\});\s*\n", re.S)
# The store's address rules change with its settings, rarely: read again after this long.
ADDRESS_RULES_S = 3600.0


def postcode_required(rules: Mapping[str, Any] | None, country: str) -> bool:
    """Whether a postcode must be given for `country` under the store's address rules: the
    country's own entry over the default; required unless they say otherwise or hide it."""
    if not rules:
        return True
    default = (rules.get("default") or {}).get("postcode") or {}
    field = {**default, **((rules.get(country) or {}).get("postcode") or {})}
    return not field.get("hidden") and bool(field.get("required", True))


class WooCommerce:
    """CommercePort over one store's Store API."""

    def __init__(self, client: WooClient, *, live_retries: int = 1) -> None:
        self._client = client
        self._live_retries = live_retries
        self._parents: dict[str, str] = {}  # variation id -> product id, as learned
        self._rules: dict[str, Any] | None = None
        self._rules_at: float | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def live_offers(self, refs: Sequence[ItemRef]) -> dict[ItemRef, LiveOffer]:
        wanted = list(dict.fromkeys(refs))
        if not wanted:
            return {}
        products = [r.product for r in wanted if r.variation is None]
        variations = [r.variation for r in wanted if r.variation is not None]
        found: dict[str, dict[str, Any]] = {}
        for ids, extra in ((products, {}), (variations, {"type": "variation"})):
            for chunk in _chunks(ids, PAGE_SIZE):
                params = {"include": ",".join(chunk), "per_page": str(PAGE_SIZE), **extra}
                response = await self._client.store(
                    "GET", "/products", params=params, retries=self._live_retries
                )
                for item in _json_list(response):
                    found[str(item.get("id"))] = item
        offers: dict[ItemRef, LiveOffer] = {}
        for ref in wanted:
            found_item = found.get(ref.variation or ref.product)
            if found_item is None:
                continue  # gone, unpublished or never existed: not sold now
            if ref.variation is not None:
                if str(found_item.get("parent")) != ref.product:
                    continue  # a variation of another product: not this item
                self._parents[ref.variation] = ref.product
            elif found_item.get("type") == "variable":
                # The parent alone is not sold: Woo gives it the lowest variation's price and
                # is_purchasable, which would read as one price and stock for every option.
                continue
            offers[ref] = _offer(ref, found_item)
        return offers

    async def read_cart(self, handle: str | None) -> ProviderCart:
        response = await self._client.store("GET", "/cart", cart_token=handle)
        if handle is not None and response.status_code in (400, 401, 403):
            # An expired or foreign token: start a new cart rather than fail the shopper.
            response = await self._client.store("GET", "/cart")
        if response.status_code != 200:
            raise _store_error(response)
        cart = await self._cart(response, handle)
        # Woo answers an unknown token with a new cart (and a token naming it).
        continued = handle is None or cart.cart_id == _cart_id(handle)
        return cart if continued else cart.model_copy(update={"continued": False})

    async def add_to_cart(self, handle: str, ref: ItemRef, quantity: int) -> ProviderCart:
        body = {"id": int(ref.variation or ref.product), "quantity": quantity}
        response = await self._client.store_effect("/cart/add-item", body, handle)
        answered = _token(response)
        renamed = answered is not None and _cart_id(answered) != _cart_id(handle)
        if response.status_code in (401, 403) or renamed:
            # An unknown or expired Cart-Token: Woo refuses the write (401 missing_nonce, as
            # checked on WC 11.3) and names a new empty cart. The shopper's cart is gone; never
            # let a line land in a cart they cannot see.
            raise CommerceError("rejected", "cart_expired", status=response.status_code)
        if response.status_code not in (200, 201):
            raise _store_error(response)
        if ref.variation:
            self._parents[ref.variation] = ref.product
        try:
            return await self._cart(response, handle)
        except CommerceError as error:
            # Woo answered 2xx: the line is in the cart. A reply we cannot read (a body that is
            # not JSON, a variation lookup that fails) must never pass for a refusal, or the
            # offer is freed and the next click adds it again; the caller reads the cart back.
            raise EffectOutcomeUnknown(f"added, reply unreadable: {error.detail}") from error

    async def order(self, proof: OrderProof) -> OrderView | None:
        response = await self._client.store(
            "GET",
            f"/order/{proof.order_id}",
            params={"key": proof.order_key, "billing_email": proof.email},
        )
        if response.status_code in (400, 401, 403, 404):
            return None  # wrong number, key or email: the same answer for each
        if response.status_code != 200:
            raise _store_error(response)
        data = _json_dict(response)
        totals = data.get("totals") or {}
        try:
            return OrderView(
                order_id=int(data["id"]),
                status=str(data["status"]),
                items=tuple(
                    OrderItem(name=str(i["name"]), quantity=int(i["quantity"]))
                    for i in data.get("items", [])
                ),
                total=_money(totals.get("total_price"), totals.get("currency_minor_unit")),
                currency=totals.get("currency_code"),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CommerceError("malformed", "order") from error

    # Returns are not wired to WooCommerce: the core plugin has no return requests (refunds
    # only, an admin act), and each returns plugin has its own API. A site that serves the
    # return workflow uses a shop that records returns; on Woo sites returns stay off.
    async def returns(self, proof: OrderProof) -> list[ReturnReceipt]:
        return []

    async def request_return(
        self, proof: OrderProof, item: str, quantity: int, reason: ReturnReason, reference: str
    ) -> ReturnReceipt:
        raise CommerceError("rejected", "this shop does not take return requests")

    # The guided checkout (application/checkout.py): the shopper's own Store API cart.
    async def checkout_view(self, handle: str) -> CheckoutView:
        response = await self._client.store("GET", "/cart", cart_token=handle)
        if response.status_code != 200:
            raise _store_error(response)
        return await self._with_rules(checkout_view(_json_dict(response)))

    async def change_cart(
        self, handle: str, op: CartOp, value: str, quantity: int = 0
    ) -> CheckoutView:
        """One cart edit, sent once; the reply is the cart after it."""
        edits: dict[str, tuple[str, dict[str, Any]]] = {
            "set_quantity": ("/cart/update-item", {"key": value, "quantity": quantity}),
            "remove": ("/cart/remove-item", {"key": value}),
            "apply_coupon": ("/cart/apply-coupon", {"code": value}),
            "remove_coupon": ("/cart/remove-coupon", {"code": value}),
        }
        resource, body = edits[op]
        return await self._checkout_effect(resource, body, handle)

    async def set_customer(self, handle: str, address: Address) -> CheckoutView:
        fields = _woo_address(address)
        body = {
            "billing_address": fields,
            "shipping_address": {k: v for k, v in fields.items() if k != "email"},
        }
        return await self._checkout_effect("/cart/update-customer", body, handle)

    async def select_rate(self, handle: str, package_id: int, rate_id: str) -> CheckoutView:
        body = {"package_id": package_id, "rate_id": rate_id}
        return await self._checkout_effect("/cart/select-shipping-rate", body, handle)

    async def place_order(
        self, handle: str, address: Address, payment_method: str
    ) -> dict[str, Any]:
        """Create the order from this cart (sent once, never retried): the store's reply."""
        fields = _woo_address(address)
        body = {
            "billing_address": fields,
            "shipping_address": {k: v for k, v in fields.items() if k != "email"},
            "payment_method": payment_method,
        }
        # Placing an order runs payment, stock and email hooks: far slower than a cart edit.
        response = await self._client.store_effect("/checkout", body, handle, read_s=CHECKOUT_S)
        if response.status_code not in (200, 201):
            raise _store_error(response)
        data = _json_dict(response)
        return {"order_id": str(data.get("order_id", "")), "status": str(data.get("status", ""))}

    async def _checkout_effect(
        self, resource: str, body: dict[str, Any], handle: str
    ) -> CheckoutView:
        response = await self._client.store_effect(resource, body, handle)
        if response.status_code in (401, 403):
            raise CommerceError("rejected", "cart_expired", status=response.status_code)
        if response.status_code not in (200, 201):
            raise _store_error(response)
        return await self._with_rules(checkout_view(_json_dict(response)))

    async def _with_rules(self, view: CheckoutView) -> CheckoutView:
        """The view with the store's postcode requirement for its address's country."""
        now = time.monotonic()
        if self._rules_at is None or now - self._rules_at > ADDRESS_RULES_S:
            self._rules, self._rules_at = await self._client.address_rules(), now
        needs = postcode_required(self._rules, view.address.country)
        return view.model_copy(update={"needs_postcode": needs})

    async def _cart(self, response: httpx2.Response, sent: str | None) -> ProviderCart:
        handle = response.headers.get("Cart-Token") or sent
        if not handle:
            raise CommerceError("malformed", "the store sent no Cart-Token")
        cart_id = _cart_id(handle)
        data = _json_dict(response)
        lines = []
        for item in data.get("items", []):
            try:
                item_id = str(item["id"])
                prices = item.get("prices") or {}
                options = {
                    str(v.get("attribute", "")).lower(): str(v.get("value", ""))
                    for v in item.get("variation", [])
                }
                lines.append(
                    ProviderCartLine(
                        key=str(item["key"]),
                        ref=await self._ref_of(item_id, item.get("type")),
                        sku=item.get("sku") or None,
                        name=str(item.get("name", "")),
                        options=options,
                        quantity=int(item["quantity"]),
                        unit_price=_money(prices.get("price"), prices.get("currency_minor_unit")),
                    )
                )
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                # AttributeError: an item, a variation or prices that is not an object.
                raise CommerceError("malformed", "cart item") from error
        totals = data.get("totals") or {}
        return ProviderCart(
            handle=handle,
            cart_id=cart_id,
            lines=tuple(lines),
            subtotal=_money(totals.get("total_items"), totals.get("currency_minor_unit")),
            currency=totals.get("currency_code"),
        )

    async def _ref_of(self, item_id: str, kind: Any) -> ItemRef:
        """A cart line's item: Woo names a variation by its own id only."""
        if item_id in self._parents:
            return ItemRef(product=self._parents[item_id], variation=item_id)
        if kind != "variation":
            return ItemRef(product=item_id)
        response = await self._client.store("GET", f"/products/{item_id}")
        found = _json_dict(response) if response.status_code == 200 else {}
        parent = str(found.get("parent") or "")
        if not parent or parent == "0":
            raise CommerceError("malformed", "a variation without its product")
        self._parents[item_id] = parent
        return ItemRef(product=parent, variation=item_id)


class WooCatalog:
    """The catalog as the REST API holds it, for the sync (CatalogSource)."""

    def __init__(self, client: WooClient) -> None:
        self._client = client

    @property
    def requests(self) -> int:
        return self._client.requests

    async def aclose(self) -> None:
        await self._client.aclose()

    async def categories(self) -> list[SyncedCategory]:
        rows = await self._pages("/products/categories", {})
        slugs = {str(c["id"]): str(c["slug"]) for c in rows}
        return [
            SyncedCategory(
                external_id=str(c["id"]),
                slug=str(c["slug"]),
                name=html.unescape(str(c["name"])),
                parent=slugs.get(str(c.get("parent") or 0)),
            )
            for c in rows
        ]

    async def products(self, modified_after: str | None = None) -> list[SyncedProduct]:
        """Every published product (a full sync), or every product of any status changed
        after `modified_after` (UTC ISO; a poll), with its variations."""
        params = {"status": "publish"}
        if modified_after is not None:
            params = {"status": "any", "modified_after": modified_after, "dates_are_gmt": "true"}
        return [await self._with_variations(p) for p in await self._pages("/products", params)]

    async def product(self, external_id: str) -> SyncedProduct | None:
        """One product as it is now; a variation's id gives its product. None: gone."""
        response = await self._client.rest(f"/products/{int(external_id)}")
        if response.status_code == 404:
            return None
        data = _json_dict(response)
        parent = data.get("parent_id") or 0
        if data.get("type") == "variation" and parent:
            return await self.product(str(parent))
        return await self._with_variations(data)

    async def listing(self) -> dict[str, str]:
        """Published product ids and their last modification: the reconciliation's view."""
        rows = await self._pages(
            "/products", {"status": "publish", "_fields": "id,date_modified_gmt"}
        )
        return {str(r["id"]): str(r["date_modified_gmt"]) for r in rows}

    async def _pages(self, resource: str, params: Mapping[str, str]) -> list[dict[str, Any]]:
        """Every page of a collection, in order (page 1 is not the catalog)."""
        rows: list[dict[str, Any]] = []
        page, pages = 1, 1
        while page <= pages:
            # By id, oldest first: a product created while the pages are read lands at the
            # end instead of shifting one already read onto the next page.
            query = {"orderby": "id", "order": "asc", **params}
            query |= {"per_page": str(PAGE_SIZE), "page": str(page)}
            response = await self._client.rest(resource, query)
            if response.status_code == 404:
                return rows
            rows += _json_list(response)
            pages = int(response.headers.get("X-WP-TotalPages", "1") or 1)
            page += 1
        return rows

    async def _with_variations(self, data: Mapping[str, Any]) -> SyncedProduct:
        variations: list[dict[str, Any]] = []
        if data.get("type") == "variable":
            variations = await self._pages(f"/products/{int(data['id'])}/variations", {})
        try:
            return _synced(data, variations)
        except (KeyError, TypeError, ValueError) as error:
            raise CommerceError("malformed", "product") from error


def _synced(p: Mapping[str, Any], variations: list[dict[str, Any]]) -> SyncedProduct:
    visible = p.get("catalog_visibility", "visible") in ("visible", "catalog", "search")
    variants = tuple(
        SyncedVariant(
            external_id=str(v["id"]),
            sku=v.get("sku") or None,
            options={str(a["name"]): html.unescape(str(a["option"])) for a in v["attributes"]},
            price=_amount(v.get("price")),
            regular_price=_amount(v.get("regular_price") or v.get("price")),
            stock_status=_stock(v.get("stock_status")),
            stock_quantity=v.get("stock_quantity"),
            active=v.get("status", "publish") == "publish",
        )
        for v in variations
    )
    images = p.get("images") or []
    return SyncedProduct(
        external_id=str(p["id"]),
        sku=p.get("sku") or None,
        slug=str(p["slug"]),
        name=html.unescape(str(p["name"])),
        kind=str(p.get("type", "simple")),
        active=p.get("status") == "publish" and visible,
        # Most specific first: a child category before its parent.
        categories=tuple(str(c["slug"]) for c in p.get("categories", [])),
        brands=tuple(str(b.get("slug", "")) for b in p.get("brands", []) if b.get("slug")),
        tags=tuple(html.unescape(str(t["name"])) for t in p.get("tags", [])),
        options={
            str(a["name"]): tuple(html.unescape(str(o)) for o in a.get("options", []))
            for a in p.get("attributes", [])
            if a.get("variation")
        },
        description=_text(p.get("description")),
        short_description=_text(p.get("short_description")),
        permalink=p.get("permalink"),
        image=str(images[0]["src"]) if images else None,
        price=_amount(p.get("price")),
        regular_price=_amount(p.get("regular_price") or p.get("price")),
        stock_status=_stock(p.get("stock_status")),
        stock_quantity=p.get("stock_quantity"),
        featured=bool(p.get("featured")),
        rating=float(p.get("average_rating") or 0),
        rating_count=int(p.get("rating_count") or 0),
        created=str(p.get("date_created_gmt") or ""),
        modified=str(p["date_modified_gmt"]),
        variants=variants,
    )


def _amount(value: Any) -> float:
    return float(value) if value not in (None, "") else 0.0


def _stock(value: Any) -> StockStatus:
    return value if value in ("instock", "outofstock", "onbackorder") else "outofstock"


def _text(markup: Any) -> str:
    """Plain text from the shop's HTML: tags dropped, entities decoded, spaces folded."""
    text = re.sub(r"<[^>]+>", " ", str(markup or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _offer(ref: ItemRef, item: Mapping[str, Any]) -> LiveOffer:
    try:
        prices = item["prices"]
        minor = prices.get("currency_minor_unit")
        price = _money(prices["price"], minor)
        regular = _money(prices.get("regular_price") or prices["price"], minor)
        status: StockStatus = "instock"
        if not item.get("is_in_stock", False):
            status = "outofstock"
        elif item.get("is_on_backorder"):
            status = "onbackorder"
        limit = (item.get("add_to_cart") or {}).get("maximum")
        return LiveOffer(
            ref=ref,
            price=price,
            regular_price=max(regular, price),
            stock_status=status,
            purchasable=bool(item.get("is_purchasable", False)),
            max_quantity=int(limit) if isinstance(limit, int) and limit < NO_LIMIT else None,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise CommerceError("malformed", "product") from error


def checkout_view(data: Mapping[str, Any]) -> CheckoutView:
    """A Store API cart as the guided checkout shows it (amounts in major units)."""
    try:
        totals = data.get("totals") or {}
        unit = totals.get("currency_minor_unit")
        lines = tuple(
            CheckoutLine(
                key=str(item["key"]),
                product_id=str(item["id"]),
                name=html.unescape(str(item.get("name", ""))),
                options={
                    str(v.get("attribute", "")): str(v.get("value", ""))
                    for v in item.get("variation", [])
                },
                quantity=int(item["quantity"]),
                unit_price=_money((item.get("prices") or {}).get("price", 0), unit),
                line_total=_money((item.get("totals") or {}).get("line_total", 0), unit),
                image=next(
                    (
                        str(i.get("thumbnail"))
                        for i in item.get("images") or []
                        if i.get("thumbnail")
                    ),
                    None,
                ),
                sku=str(item.get("sku") or "") or None,
            )
            for item in data.get("items", [])
        )
        coupons = tuple(
            Coupon(
                code=str(c["code"]),
                discount=_money((c.get("totals") or {}).get("total_discount", 0), unit),
            )
            for c in data.get("coupons", [])
        )
        rates = tuple(
            ShippingRate(
                package_id=int(package.get("package_id", 0)),
                rate_id=str(rate["rate_id"]),
                name=html.unescape(str(rate.get("name", ""))),
                price=_money(rate.get("price", 0), rate.get("currency_minor_unit", unit)),
                selected=bool(rate.get("selected")),
                description=html.unescape(str(rate.get("description") or ""))[:200],
                delivery_time=html.unescape(str(rate.get("delivery_time") or ""))[:80],
            )
            for package in data.get("shipping_rates", [])
            for rate in package.get("shipping_rates", [])
        )
        b = data.get("billing_address") or {}
        address = Address(
            **{k: str(b.get(k) or "") for k in Address.model_fields if k != "country"},
            country=str(b.get("country") or "SA"),
        )
        shipping = totals.get("total_shipping")
        return CheckoutView(
            lines=lines,
            coupons=coupons,
            totals=Totals(
                items=_money(totals.get("total_items", 0), unit),
                discount=_money(totals.get("total_discount", 0), unit),
                shipping=None if shipping is None else _money(shipping, unit),
                tax=_money(totals.get("total_tax", 0), unit),
                total=_money(totals.get("total_price", 0), unit),
                currency=totals.get("currency_code"),
            ),
            shipping_rates=rates,
            payment_methods=tuple(str(m) for m in data.get("payment_methods", [])),
            address=address,
            needs_shipping=bool(data.get("needs_shipping")),
            errors=tuple(
                str(e.get("code", "")) for e in data.get("errors", []) if isinstance(e, dict)
            ),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise CommerceError("malformed", "checkout cart") from error


def _woo_address(address: Address) -> dict[str, str]:
    return address.model_dump()


def _token(response: httpx2.Response) -> str | None:
    return response.headers.get("cart-token")


def _store_error(response: httpx2.Response) -> CommerceError:
    """A Store API refusal, by its error code (never its message, which may echo input)."""
    status = response.status_code
    try:
        code = str(response.json().get("code", ""))
    except ValueError:
        code = ""
    if status in (401, 403) and "cart" not in code:
        return CommerceError("unauthorized", code or f"status {status}", status=status)
    if "stock" in code:
        kind = "out_of_stock"
    elif any(w in code for w in ("variation", "attributes", "purchasable", "invalid_product")):
        kind = "invalid_item"
    elif status == 404:
        kind = "not_found"
    elif status == 429 or status >= 500:
        kind = "unavailable"
    else:
        kind = "rejected"
    return CommerceError(kind, code or f"status {status}", status=status)  # type: ignore[arg-type]


def _money(amount: Any, minor_unit: Any) -> float:
    """Store API amounts are integer strings in minor units ("1800" with 2 -> 18.0)."""
    digits = int(minor_unit) if minor_unit is not None else 2
    scale: int = 10**digits
    return round(int(amount) / scale, digits)


def _json_dict(response: httpx2.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as error:
        raise CommerceError("malformed", "not JSON") from error
    if not isinstance(data, dict):
        raise CommerceError("malformed", "expected an object")
    return data


def _json_list(response: httpx2.Response) -> list[dict[str, Any]]:
    if response.status_code != 200:
        raise _store_error(response)
    try:
        data = response.json()
    except ValueError as error:
        raise CommerceError("malformed", "not JSON") from error
    if not isinstance(data, list):
        raise CommerceError("malformed", "expected a list")
    return [item for item in data if isinstance(item, dict)]


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _encode(value: str) -> str:
    """PHP rawurlencode (RFC 3986), as WooCommerce encodes for its signature."""
    return quote(value, safe="-._~")


def _retry_after(response: httpx2.Response) -> float:
    try:
        return max(0.0, float(response.headers.get("Retry-After", "")))
    except ValueError:
        return float("inf")
