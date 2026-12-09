"""The guided checkout: the shopper's own shop cart, edited and ordered from the widget.

POST /api/v1/checkout/view      the cart as the checkout shows it, with its revision
POST /api/v1/checkout/cart      a cart edit (quantity, remove, coupon) on the visitor's click
POST /api/v1/checkout/details   address and delivery option
POST /api/v1/checkout/place     the visitor's explicit confirmation of one revision

Every call carries the visitor token and, in its JSON body (`shop_cart`, like a cart offer's
confirmation), the storefront's cart token (never logged). A body field, not a custom header:
proxies in front of a site forward an allow-list of headers, and one that dropped the header
left the checkout empty with only "that did not work". The
visitor's click reaches `place`; a spoken confirmation goes through the same service
(CheckoutService.place_spoken), never on the model's word alone.
"""

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from vagent.adapters.inbound.http.visitor import VisitorScope
from vagent.application.checkout import CheckoutService, CheckoutShop, PlaceResult
from vagent.domain.checkout import Address, CartOp, CheckoutView
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown

router = APIRouter(prefix="/api/v1/checkout", tags=["checkout"])

CartToken = Annotated[str, Field(min_length=8, max_length=1024)]


class Checkout(BaseModel):
    view: CheckoutView
    revision: str
    payment_method: str = ""  # the one chosen last, on the screen or said to the agent


class Read(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_cart: CartToken
    payment_method: str = Field(default="", max_length=40)


class CartChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_cart: CartToken
    op: CartOp
    value: str = Field(min_length=1, max_length=64)  # a line key or a coupon code
    quantity: int = Field(default=0, ge=0, le=99)
    payment_method: str = Field(default="", max_length=40)


class Details(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_cart: CartToken
    address: Address | None = None
    package_id: int | None = None
    rate_id: str | None = Field(default=None, max_length=80)
    payment_method: str = Field(default="", max_length=40)


class Place(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_cart: CartToken
    revision: str = Field(pattern=r"^[a-f0-9]{16}$")
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    payment_method: str = Field(min_length=1, max_length=40)
    address: Address


def _shop(request: Request, scope: Any) -> tuple[CheckoutService, CheckoutShop]:
    shop = request.app.state.commerce.get(scope.site_id)
    if shop is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, {"code": "no_shop"})
    return request.app.state.checkout, shop


def _failed(error: CommerceError | EffectOutcomeUnknown) -> HTTPException:
    if isinstance(error, EffectOutcomeUnknown):
        return HTTPException(status.HTTP_502_BAD_GATEWAY, {"code": "unknown"})
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if error.kind == "unavailable"
        else status.HTTP_409_CONFLICT
    )
    return HTTPException(code, {"code": error.detail, "kind": error.kind})


@router.post("/view")
async def read(body: Read, scope: VisitorScope, request: Request) -> Checkout:
    service, shop = _shop(request, scope)
    cart, payment_method = body.shop_cart, body.payment_method
    try:
        view = await service.view(shop, cart)
    except CommerceError as error:
        raise _failed(error) from error
    service.note_payment(cart, payment_method)
    payment_method = payment_method or service.payment(cart) or ""
    return Checkout(
        view=view, revision=view.revision(payment_method), payment_method=payment_method
    )


@router.post("/cart")
async def change(body: CartChange, scope: VisitorScope, request: Request) -> Checkout:
    service, shop = _shop(request, scope)
    cart = body.shop_cart
    try:
        view = await service.change(shop, cart, body.op, body.value, body.quantity)
    except (CommerceError, EffectOutcomeUnknown) as error:
        raise _failed(error) from error
    service.note_payment(cart, body.payment_method)
    return Checkout(view=view, revision=view.revision(body.payment_method))


@router.post("/details")
async def details(body: Details, scope: VisitorScope, request: Request) -> Checkout:
    service, shop = _shop(request, scope)
    cart = body.shop_cart
    try:
        view = (
            await service.set_address(shop, cart, body.address)
            if body.address
            else await service.view(shop, cart)
        )
        if body.package_id is not None and body.rate_id:
            view = service.with_address(
                cart, await shop.select_rate(cart, body.package_id, body.rate_id)
            )
    except (CommerceError, EffectOutcomeUnknown) as error:
        raise _failed(error) from error
    service.note_payment(cart, body.payment_method)
    return Checkout(view=view, revision=view.revision(body.payment_method))


@router.post("/place")
async def place(body: Place, scope: VisitorScope, request: Request) -> PlaceResult:
    service, shop = _shop(request, scope)
    cart = body.shop_cart
    try:
        return await service.place(
            shop,
            cart,
            scope=scope,
            revision=body.revision,
            idempotency_key=body.idempotency_key,
            payment_method=body.payment_method,
            address=body.address,
        )
    except CommerceError as error:
        raise _failed(error) from error
