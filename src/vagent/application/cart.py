"""Cart proposals and their confirmation: the only way the agent's shop cart changes.

The model may only ask for a proposal (`propose`): an exact line resolved from the catalog
(product, variant, quantity, price). Nothing changes until the visitor clicks confirm in the
widget, which calls `confirm` with the proposal id and a fresh idempotency key. Confirm
revalidates the line against the catalog and applies it at most once, whatever the number
of clicks, retries or keys. Model text ("ok, add it") is never a confirmation.

On a commerce site the line is also checked with the shop's live offer, at proposal and
again at confirmation (application/live.py): the shop's price is the one offered, an item it
no longer sells or has too few of is refused, and if the shop cannot be asked no proposal is
made and no confirmation goes through.
"""

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog

from vagent.application.live import ref_for, same_price
from vagent.application.ports import CommercePort, SessionStore
from vagent.application.services.catalog import CatalogError, CatalogService
from vagent.domain.cart import Cart, CartLine, CartProposal, ConfirmStatus
from vagent.domain.catalog import Product
from vagent.domain.commerce import CommerceError
from vagent.domain.sessions import Session, SessionKey

logger = structlog.stdlib.get_logger("vagent.cart")

MAX_QUANTITY = 5
MAX_PROPOSALS = 10  # per session; older offers can no longer be confirmed


@dataclass(frozen=True)
class Confirmation:
    status: ConfirmStatus
    line: CartLine | None = None  # the line as added (added, already_added) or as now (changed)
    cart: Cart | None = None
    detail: str = ""


class CartService:
    def __init__(
        self,
        sessions: SessionStore,
        *,
        ttl: timedelta = timedelta(minutes=15),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._ttl = ttl
        self._clock = clock

    async def propose(
        self,
        catalog: CatalogService,
        key: SessionKey,
        product_id: str,
        quantity: int,
        variant: str | None,
        commerce: CommercePort | None = None,
    ) -> CartProposal:
        """An exact, available line for the product; raises CatalogError if there is none."""
        options = options_in(catalog.get(product_id), variant or "", catalog)
        line = resolve_line(catalog, product_id, quantity, options)
        if commerce is not None:
            line = await live_line(commerce, catalog, line)
        proposal = CartProposal(
            proposal_id=secrets.token_urlsafe(12), line=line, created_at=self._clock()
        )

        def add(session: Session) -> Session:
            proposals = (*session.proposals, proposal)[-MAX_PROPOSALS:]
            return session.model_copy(update={"proposals": proposals})

        await self._sessions.update(key, add)
        return proposal

    async def confirm(
        self,
        catalog: CatalogService,
        session: SessionKey,
        proposal_id: str,
        key: str,
        commerce: CommercePort | None = None,
    ) -> Confirmation:
        """Apply a proposal the visitor confirmed. Raises UnknownSession."""
        outcome: list[Confirmation] = []
        # The shop is asked before the session is locked (no lock held across a request).
        live: CartLine | CatalogError | None = None
        if commerce is not None:
            live = await self._live_terms(catalog, commerce, session, proposal_id)

        def apply(session: Session) -> Session:
            # Runs atomically in the store (in PostgreSQL under the session row's lock): check
            # and write cannot interleave with a second confirmation, so the line is added once.
            found = next((p for p in session.proposals if p.proposal_id == proposal_id), None)
            if found is None or self._clock() - found.created_at > self._ttl:
                outcome.append(Confirmation("expired", detail="offer expired or unknown"))
                return session
            if found.confirmed_with is not None:
                outcome.append(Confirmation("already_added", found.line, session.cart))
                return session
            try:
                current = resolve_line(
                    catalog, found.line.product_id, found.line.quantity, found.line.options
                )
            except CatalogError as gone:
                outcome.append(Confirmation("changed", detail=gone.code))
                return session
            if isinstance(live, CatalogError):
                outcome.append(Confirmation("changed", detail=live.code))
                return session
            if live is not None:
                current = live
            if current != found.line:
                outcome.append(Confirmation("changed", current, detail="price changed"))
                return session
            cart = _with(session.cart, found.line)
            confirmed = found.model_copy(update={"confirmed_with": key})
            proposals = tuple(confirmed if p is found else p for p in session.proposals)
            outcome.append(Confirmation("added", found.line, cart))
            return session.model_copy(update={"cart": cart, "proposals": proposals})

        await self._sessions.update(session, apply)
        result = outcome[0]
        logger.info(
            "cart confirmation",
            status=result.status,
            proposal_id=proposal_id,
            idempotency_key=key,
            detail=result.detail or None,
        )
        return result

    async def _live_terms(
        self, catalog: CatalogService, commerce: CommercePort, key: SessionKey, proposal_id: str
    ) -> CartLine | CatalogError | None:
        session = await self._sessions.get(key.scope, key.session_id)
        proposals = session.proposals if session else ()
        found = next((p for p in proposals if p.proposal_id == proposal_id), None)
        if found is None or found.confirmed_with is not None:
            return None  # expired, unknown or already added: decided under the lock
        try:
            return await live_line(commerce, catalog, found.line)
        except CatalogError as refused:
            return refused


async def live_line(commerce: CommercePort, catalog: CatalogService, line: CartLine) -> CartLine:
    """The line on the shop's live terms; raises CatalogError when the shop would not sell
    it as is, or cannot be asked."""
    product = catalog.get(line.product_id)
    variant = next((v for v in product.variants if v.sku == line.sku), None)
    ref = ref_for(product, variant)
    if ref is None:
        raise CatalogError("no_longer_sold", "this item is not in the shop's catalog")
    try:
        offers = await commerce.live_offers([ref])
    except CommerceError as error:
        raise CatalogError(
            "shop_unavailable", "the shop could not be asked just now; try again shortly"
        ) from error
    offer = offers.get(ref)
    if offer is None or not offer.purchasable:
        raise CatalogError("no_longer_sold", "the shop no longer sells this item")
    if offer.stock_status == "outofstock":
        raise CatalogError("out_of_stock", "this product or option is out of stock")
    if offer.max_quantity is not None and line.quantity > offer.max_quantity:
        raise CatalogError("not_enough_stock", f"only {offer.max_quantity} left")
    if same_price(offer.price, line.unit_price):
        return line  # unchanged (a float read again from minor units is not compared raw)
    return line.model_copy(update={"unit_price": offer.price})


def options_in(product: Product, text: str, catalog: CatalogService) -> dict[str, str]:
    """The product's option values named in free text: "Black 512 GB" -> color, storage.

    A colour family word names a colour option when exactly one of the product's colours is
    in that family ("blue" -> cobalt-blue), as in search; otherwise it is not an option."""
    rest = f"-{_slug(text)}-"
    chosen: dict[str, str] = {}
    for axis, values in product.options.items():
        for value in sorted(values, key=len, reverse=True):
            if f"-{value}-" in rest:
                chosen[axis] = value
                rest = rest.replace(f"-{value}-", "-", 1)
                break
    leftover = [w for w in rest.split("-") if w and w not in _NOISE]
    for word in list(leftover):
        family = [c for c in product.options.get("color", []) if word in catalog.color_words(c)]
        if "color" not in chosen and len(family) == 1:
            chosen["color"] = family[0]
            leftover.remove(word)
    if leftover:
        hint = "; ".join(f"{a}: {', '.join(v)}" for a, v in product.options.items())
        raise CatalogError("unknown_option", f"options: {hint or 'none'}")
    return chosen


_NOISE = frozenset({"gb", "color", "colour", "storage", "size", "and"})


def resolve_line(
    catalog: CatalogService, product_id: str, quantity: int, options: dict[str, str]
) -> CartLine:
    """The exact line for a product, options and quantity, from catalog data only."""
    product = catalog.get(product_id)
    chosen = _options(product, options)
    variant = next((v for v in product.variants if v.options == chosen), None)
    if product.variants and variant is None:
        missing = [axis for axis in product.options if axis not in chosen]
        hint = "; ".join(f"{a}: {', '.join(product.options[a])}" for a in missing)
        raise CatalogError("choose_option", f"ask the visitor to choose {hint}")
    status = variant.stock_status if variant else product.stock_status
    stock = variant.stock_quantity if variant else product.stock_quantity
    if status == "outofstock":
        raise CatalogError("out_of_stock", "this product or option is out of stock")
    if stock is not None and quantity > stock:
        raise CatalogError("not_enough_stock", f"only {stock} left")
    return CartLine(
        product_id=product.id,
        sku=variant.sku if variant else product.id,
        name=product.name.en,
        options=chosen,
        quantity=quantity,
        unit_price=variant.price if variant else product.price,
    )


def _options(product: Product, wanted: dict[str, str]) -> dict[str, str]:
    """Wanted options checked against the product's axes; single-value axes filled in."""
    for axis, value in wanted.items():
        if value not in product.options.get(axis, ()):
            raise CatalogError("unknown_option", f"{axis}: {value} is not offered")
    chosen = dict(wanted)
    for axis, values in product.options.items():
        if axis not in chosen and len(values) == 1:
            chosen[axis] = values[0]  # nothing to choose
    return chosen


def _slug(text: str) -> str:
    # The catalog's spelling: "Natural Titanium" -> natural-titanium, "512GB" -> 512-gb.
    text = re.sub(r"(\d)(gb|tb)\b", r"\1 \2", text.lower())
    text = re.sub(r"\b1 tb\b", "1024", re.sub(r"\b2 tb\b", "2048", text))
    return "-".join(re.findall(r"[a-z0-9]+", text))


def _with(cart: Cart, line: CartLine) -> Cart:
    """The cart with the line added; the same variant again adds to its quantity."""
    same = next((x for x in cart.lines if x.sku == line.sku), None)
    if same is None:
        return Cart(lines=(*cart.lines, line))
    merged = same.model_copy(update={"quantity": same.quantity + line.quantity})
    return Cart(lines=tuple(merged if x is same else x for x in cart.lines))
