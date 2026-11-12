"""A small WooCommerce store for tests, served through httpx2.MockTransport.

It speaks the Store API shapes checked against a real WooCommerce 11.3 store (prices as
minor-unit strings, Cart-Token header, error codes, the guest order proof), built from a
fixture catalog: product i gets id 1000 + i, its variations 5000 + a running number. Faults
can be injected into the next add-to-cart: a timeout after the store applied it, a timeout
before, a server error, or an applied add whose reply cannot be read.

Cart-Tokens are re-issued on every answer, as WooCommerce does (a signed token around the
cart session, with a new issue time each second): callers must tell carts apart by the
session inside, never by comparing tokens.
"""

import base64
import json
import secrets
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx2

from vagent.domain.catalog import Catalog, Product, Variant

# late_apply: the client gives up, the store keeps the request and applies it when the test
# says (apply_late), as PHP keeps running a request whose client disconnected.
# garbled_after_apply: a 201 whose body is not JSON, as when PHP prints a notice before it.
Fault = Literal[
    "timeout_after_apply",
    "timeout_before_apply",
    "late_apply",
    "server_error",
    "garbled_after_apply",
]


@dataclass
class _Item:
    id: int
    parent: int
    product: Product
    variant: Variant | None

    @property
    def sku(self) -> str:
        return self.variant.sku if self.variant else self.product.id


@dataclass
class FakeWooStore:
    catalog: Catalog
    items: dict[int, _Item] = field(default_factory=dict)
    carts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # by cart session
    issued: int = 0  # tokens issued: each answer names its cart with a new one
    orders: dict[int, tuple[str, str, dict[str, Any]]] = field(default_factory=dict)
    fault: Fault | None = None
    requests: list[str] = field(default_factory=list)  # "METHOD /path", in order
    late: list[tuple[httpx2.Request, str | None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        next_variation = 5000
        for i, product in enumerate(self.catalog.products):
            self.items[1000 + i] = _Item(1000 + i, 0, product, None)
            for variant in product.variants:
                self.items[next_variation] = _Item(next_variation, 1000 + i, product, variant)
                next_variation += 1

    def id_of(self, sku: str) -> int:
        return next(i.id for i in self.items.values() if i.sku == sku)

    def parent_of(self, sku: str) -> int:
        return next(i.parent for i in self.items.values() if i.sku == sku)

    def set_terms(self, sku: str, **terms: Any) -> None:
        """Change an item "in the store" (price, stock_status, stock_quantity)."""
        item = self.items[self.id_of(sku)]
        if item.variant:
            item.variant = item.variant.model_copy(update=terms)
        else:
            item.product = item.product.model_copy(update=terms)

    def add_order(self, order_id: int, key: str, email: str, name: str, quantity: int) -> None:
        body = {
            "id": order_id,
            "status": "processing",
            "items": [{"name": name, "quantity": quantity}],
            "totals": {"total_price": "15000", "currency_minor_unit": 2, "currency_code": "SAR"},
            "billing_address": {"email": email, "address_1": "never shown"},
        }
        self.orders[order_id] = (key, email, body)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    # ---- request handling ---------------------------------------------------------------

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/wp-json/wc/store/v1")
        self.requests.append(f"{request.method} {path}")
        token = _session(request.headers.get("Cart-Token"))
        if request.method == "GET" and path == "/products":
            ids = [int(x) for x in request.url.params.get("include", "").split(",") if x]
            want_variations = request.url.params.get("type") == "variation"
            found = [
                self._product(self.items[i])
                for i in ids
                if i in self.items and (self.items[i].parent != 0) == want_variations
            ]
            return httpx2.Response(200, json=found)
        if request.method == "GET" and path.startswith("/products/"):
            item = self.items.get(int(path.rsplit("/", 1)[1]))
            if item is None:
                return _error(404, "woocommerce_rest_product_invalid_id")
            return httpx2.Response(200, json=self._product(item))
        if path == "/cart" and request.method == "GET":
            if token not in self.carts:
                token = secrets.token_hex(16)
                self.carts[token] = []
            return self._cart(token, 200)
        if path == "/cart/add-item" and request.method == "POST":
            return self._add(request, token)
        if path.startswith("/order/"):
            return self._order(request, int(path.rsplit("/", 1)[1]))
        return _error(404, "rest_no_route")

    def _add(self, request: httpx2.Request, token: str | None) -> httpx2.Response:
        fault, self.fault = self.fault, None
        if fault == "timeout_before_apply":
            raise httpx2.ReadTimeout("timed out", request=request)
        if fault == "late_apply":
            self.late.append((request, token))
            raise httpx2.ReadTimeout("timed out", request=request)
        if token not in self.carts:
            return _error(403, "woocommerce_rest_cart_token_invalid")
        assert token is not None
        body = json.loads(request.content)
        item = self.items.get(int(body["id"]))
        quantity = int(body["quantity"])
        if item is None:
            return _error(400, "woocommerce_rest_cart_invalid_product")
        if item.product.variants and item.variant is None:
            return _error(400, "woocommerce_rest_missing_attributes")
        terms = item.variant or item.product
        lines = self.carts[token]
        have = sum(line["quantity"] for line in lines if line["id"] == item.id)
        if terms.stock_status == "outofstock":
            return _error(400, "woocommerce_rest_product_out_of_stock")
        if terms.stock_quantity is not None and have + quantity > terms.stock_quantity:
            return _error(400, "woocommerce_rest_product_partially_out_of_stock")
        line = next((x for x in lines if x["id"] == item.id), None)
        if line is None:
            lines.append(
                {
                    "key": secrets.token_hex(16),
                    "id": item.id,
                    "type": "variation" if item.variant else "simple",
                    "quantity": quantity,
                    "name": item.product.name.en,
                    "sku": item.sku,
                    "variation": [
                        {"attribute": axis.title(), "value": value}
                        for axis, value in (item.variant.options if item.variant else {}).items()
                    ],
                    "prices": {"price": _minor(terms.price), "currency_minor_unit": 2},
                }
            )
        else:
            line["quantity"] += quantity
        if fault == "timeout_after_apply":
            raise httpx2.ReadTimeout("timed out", request=request)
        if fault == "server_error":
            return _error(500, "internal_server_error")
        reply = self._cart(token, 201)
        if fault == "garbled_after_apply":
            garbled = b"<b>Notice</b>: deprecated call\n" + reply.content
            token_header = {"Cart-Token": reply.headers["Cart-Token"]}
            return httpx2.Response(201, content=garbled, headers=token_header)
        return reply

    def apply_late(self) -> None:
        """The store finishes the requests its clients gave up on."""
        for request, token in self.late:
            self._add(request, token)
        self.late.clear()

    def _order(self, request: httpx2.Request, order_id: int) -> httpx2.Response:
        known = self.orders.get(order_id)
        if known is None:
            return _error(404, "woocommerce_rest_invalid_order")
        key, email, body = known
        if request.url.params.get("key") != key:
            return _error(401, "woocommerce_rest_invalid_order")
        if request.url.params.get("billing_email", "").lower() != email.lower():
            return _error(401, "woocommerce_rest_invalid_billing_email")
        return httpx2.Response(200, json=body)

    def _product(self, item: _Item) -> dict[str, Any]:
        terms = item.variant or item.product
        limit = terms.stock_quantity if terms.stock_quantity is not None else 9999
        return {
            "id": item.id,
            "parent": item.parent,
            "type": "variation"
            if item.variant
            else ("variable" if item.product.variants else "simple"),
            "sku": item.sku,
            "prices": {
                "price": _minor(terms.price),
                "regular_price": _minor(terms.regular_price),
                "currency_minor_unit": 2,
                "currency_code": self.catalog.currency,
            },
            "is_in_stock": terms.stock_status != "outofstock",
            "is_on_backorder": terms.stock_status == "onbackorder",
            "is_purchasable": True,
            "add_to_cart": {"minimum": 1, "maximum": limit},
        }

    def _cart(self, token: str, status: int) -> httpx2.Response:
        lines = self.carts[token]
        total = sum(int(x["prices"]["price"]) * x["quantity"] for x in lines)
        body = {
            "items": lines,
            "totals": {
                "total_items": str(total),
                "currency_minor_unit": 2,
                "currency_code": self.catalog.currency,
            },
        }
        return httpx2.Response(status, json=body, headers={"Cart-Token": self._token(token)})

    def _token(self, session: str) -> str:
        self.issued += 1
        claims = json.dumps({"iat": self.issued, "user_id": session}).encode()
        return f"hdr.{base64.urlsafe_b64encode(claims).decode().rstrip('=')}.sig"


def _minor(amount: float) -> str:
    return str(round(amount * 100))


def _error(status: int, code: str) -> httpx2.Response:
    return httpx2.Response(status, json={"code": code, "message": "x", "data": {"status": status}})


def _session(token: str | None) -> str | None:
    """The cart session a token names (None for no token or one we cannot read)."""
    if not token:
        return None
    try:
        payload = token.split(".")[1]
        return str(
            json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["user_id"]
        )
    except IndexError, ValueError, KeyError:
        return None
