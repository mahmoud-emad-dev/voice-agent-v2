"""Cart proposals and their confirmation: the only way the agent's shop cart changes.

The model may only ask for a proposal (`propose`): an exact line resolved from the catalog
(product, variant, quantity, price). Nothing changes until the visitor clicks confirm in the
widget, which calls `confirm` with the proposal id and a fresh idempotency key. Confirm
revalidates the line against the catalog and applies it at most once, whatever the number
of clicks, retries or keys. Model text ("ok, add it") is never a confirmation.

On a commerce site the shop owns the cart (docs/adr/0009-shop-cart.md). The line is checked
with the shop's live offer at proposal and again at confirmation (application/live.py), and
the confirmed line is added to the shopper's own cart in the shop, named by the cart token
the storefront gave this browser. That effect is sent at most once per offer:

1. the offer is claimed under the session lock (effect "pending", with the item's quantity
   in the cart just before, and a digest of which cart), so concurrent clicks send one;
2. the add is sent once and never retried by us;
3. no answer, or an applied add whose reply cannot be read (EffectOutcomeUnknown): the cart
   is read back. The quantity grew by the line:
   applied. Otherwise the offer stays "unknown" and says so. The shop keeps running a
   request our client gave up on (its own limits allow about a minute), so a later click
   only reads the cart until SETTLE has passed since the send; after that, a cart still at
   the quantity read before the send means the add never happened and it may be sent again;
4. a refusal releases the claim (nothing was added; the visitor may try again).
A cart token the shop no longer knows is its own outcome (cart_expired), never "not added".
"""

import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import structlog

from vagent.application.live import ref_for, same_price
from vagent.application.ports import CommercePort, SessionStore
from vagent.application.services.catalog import CatalogError, CatalogService, size_gb
from vagent.domain.cart import Cart, CartLine, CartProposal, ConfirmStatus
from vagent.domain.catalog import Product, Variant
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown, ItemRef, ProviderCart
from vagent.domain.sessions import Session, SessionKey

logger = structlog.stdlib.get_logger("vagent.cart")

MAX_QUANTITY = 5
MAX_PROPOSALS = 10  # per session; older offers can no longer be confirmed
OFFER_TTL = timedelta(minutes=15)  # an offer older than this can no longer be confirmed
# How long after a send the shop may still apply it: above the store's longest request
# (WooCommerce on PHP-FPM: max_execution_time 30 s of CPU, the web server's 60 s read
# timeout). Before it, an unanswered or stale claim is only read from the cart, never sent
# again. A deployment setting (commerce.effect_settle_s); this is its default.
SETTLE = timedelta(seconds=90)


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
        ttl: timedelta = OFFER_TTL,
        settle: timedelta = SETTLE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._ttl = ttl
        self._settle = settle
        self._clock = clock

    async def propose(
        self,
        catalog: CatalogService,
        key: SessionKey,
        product_id: str,
        quantity: int,
        variant: str | None,
        commerce: CommercePort | None = None,
        asked_in: str = "",
    ) -> CartProposal:
        """An exact, available line for the product; raises CatalogError if there is none."""
        options = options_in(catalog.get(product_id), variant or "", catalog)
        line = resolve_line(catalog, product_id, quantity, options)
        if commerce is not None:
            line = await live_line(commerce, catalog, line)
        proposal = CartProposal(
            proposal_id=secrets.token_urlsafe(12),
            line=line,
            created_at=self._clock(),
            asked_in=asked_in,
        )

        def add(session: Session) -> Session:
            proposals = (*session.proposals, proposal)[-MAX_PROPOSALS:]
            return session.model_copy(update={"proposals": proposals})

        await self._sessions.update(key, add)
        return proposal

    async def ask_again(self, key: SessionKey, proposal_id: str, asked_in: str) -> None:
        """The offer's question is put to the visitor once more, in the turn `asked_in`: their
        next turn answers it. Without this an offer asked again could never be accepted."""

        def renew(session: Session) -> Session:
            now = {"created_at": self._clock(), "asked_in": asked_in}
            return session.model_copy(
                update={
                    "proposals": tuple(
                        p.model_copy(update=now)
                        if p.proposal_id == proposal_id and not p.confirmed_with
                        else p
                        for p in session.proposals
                    )
                }
            )

        await self._sessions.update(key, renew)

    async def confirm(
        self,
        catalog: CatalogService,
        session: SessionKey,
        proposal_id: str,
        key: str,
        commerce: CommercePort | None = None,
        shop_cart: str | None = None,
    ) -> Confirmation:
        """Apply a proposal the visitor confirmed. Raises UnknownSession."""
        if commerce is not None:
            result = await self._confirm_in_shop(
                catalog, commerce, session, proposal_id, key, shop_cart
            )
        else:
            result = await self._confirm_here(catalog, session, proposal_id, key)
        logger.info(
            "cart confirmation",
            status=result.status,
            proposal_id=proposal_id,
            idempotency_key=key,
            detail=result.detail or None,
        )
        return result

    async def _confirm_here(
        self, catalog: CatalogService, session: SessionKey, proposal_id: str, key: str
    ) -> Confirmation:
        """A site without a shop backend: the cart lives in the session."""
        outcome: list[Confirmation] = []

        def apply(session: Session) -> Session:
            # Runs atomically in the store (in PostgreSQL under the session row's lock): check
            # and write cannot interleave with a second confirmation, so the line is added once.
            found = _find(session, proposal_id)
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
            if current != found.line:
                outcome.append(Confirmation("changed", current, detail="price changed"))
                return session
            cart = _with(session.cart, found.line)
            confirmed = found.model_copy(update={"confirmed_with": key})
            outcome.append(Confirmation("added", found.line, cart))
            return _replace(session, confirmed, cart=cart)

        await self._sessions.update(session, apply)
        return outcome[0]

    async def _confirm_in_shop(
        self,
        catalog: CatalogService,
        commerce: CommercePort,
        key: SessionKey,
        proposal_id: str,
        idempotency_key: str,
        handle: str | None,
    ) -> Confirmation:
        """A commerce site: add the line to the shopper's cart in the shop, at most once."""
        if handle is None:
            return Confirmation("cart_expired", detail="no shop cart was sent")
        session = await self._sessions.get(key.scope, key.session_id)
        found = _find(session, proposal_id) if session else None
        now = self._clock()
        if found is None or (found.effect is None and now - found.created_at > self._ttl):
            return Confirmation("expired", detail="offer expired or unknown")
        if found.effect == "applied":
            return Confirmation("already_added", found.line)
        # effect_at is the time of the send (claim); it is never moved by an outcome.
        settling = found.effect_at is not None and now - found.effect_at < self._settle
        if found.effect == "pending" and settling:
            return Confirmation("in_progress", found.line)
        ref = _ref(catalog, found.line)
        if ref is None:
            return Confirmation("changed", detail="no_longer_sold")
        try:
            cart = await commerce.read_cart(handle)
        except CommerceError as error:
            return Confirmation("refused", found.line, detail=error.kind)
        if not cart.continued:
            return Confirmation("cart_expired", detail="the shop no longer knows this cart")
        cart_ref = _digest(cart.cart_id)  # handles are re-issued; the cart's id is stable
        if found.effect is not None and found.cart_ref != cart_ref:
            # Sent to another cart than this browser's: only that cart could tell.
            return Confirmation("unknown", found.line, detail="sent to another cart")
        if found.effect is not None:  # unknown (or a stale claim): reconcile before anything
            assert found.baseline is not None
            seen = cart.quantity_of(ref)
            if seen >= found.baseline + found.line.quantity:
                return await self._record(key, found, "applied", cart, catalog)
            if seen != found.baseline:
                return Confirmation("unknown", found.line, detail="cart changed meanwhile")
            if settling:  # the shop may still apply the first send: read, never resend
                return Confirmation("unknown", found.line, detail="not in the cart yet")
            # Not in the cart, long after the send: it never landed; this click may send it.
        try:
            line = await live_line(commerce, catalog, found.line)
        except CatalogError as refused:
            await self._release(key, found)
            return Confirmation("changed", detail=refused.code)
        if line != found.line:
            await self._release(key, found)
            return Confirmation("changed", line, detail="price changed")
        claimed = await self._claim(key, found, idempotency_key, cart.quantity_of(ref), cart_ref)
        if claimed is not None:
            return claimed
        try:
            after = await commerce.add_to_cart(handle, ref, line.quantity)
        except CommerceError as error:
            await self._release(key, found)
            if error.detail == "cart_expired":
                return Confirmation("cart_expired", detail="the shop no longer knows this cart")
            return Confirmation("refused", line, detail=error.kind)
        except EffectOutcomeUnknown:
            return await self._reconcile(catalog, commerce, key, found, handle, ref)
        return await self._record(key, found, "applied", after, catalog)

    async def _claim(
        self, key: SessionKey, seen: CartProposal, idem: str, baseline: int, cart_ref: str
    ) -> Confirmation | None:
        """Mark the offer as being applied, if it is still as it was read; else the outcome."""
        lost: list[Confirmation] = []

        def claim(session: Session) -> Session:
            found = _find(session, seen.proposal_id)
            if found is None or (found.effect, found.effect_at) != (seen.effect, seen.effect_at):
                lost.append(Confirmation("in_progress", seen.line))  # another click won
                return session
            pending = found.model_copy(
                update={
                    "confirmed_with": idem,
                    "effect": "pending",
                    "effect_at": self._clock(),
                    "baseline": baseline,
                    "cart_ref": cart_ref,
                }
            )
            return _replace(session, pending)

        await self._sessions.update(key, claim)
        return lost[0] if lost else None

    async def _release(self, key: SessionKey, seen: CartProposal) -> None:
        """Nothing was added: the offer can be confirmed again."""

        def release(session: Session) -> Session:
            found = _find(session, seen.proposal_id)
            if found is None or found.effect == "applied":
                return session
            free = found.model_copy(
                update={"confirmed_with": None, "effect": None, "effect_at": None}
            )
            return _replace(session, free)

        await self._sessions.update(key, release)

    async def _reconcile(
        self,
        catalog: CatalogService,
        commerce: CommercePort,
        key: SessionKey,
        seen: CartProposal,
        handle: str,
        ref: ItemRef,
    ) -> Confirmation:
        """The add was sent and no answer came: the cart says what happened, never a retry."""
        session = await self._sessions.get(key.scope, key.session_id)
        claimed = _find(session, seen.proposal_id) if session else None
        assert claimed is not None and claimed.baseline is not None
        try:
            cart = await commerce.read_cart(handle)
        except CommerceError:
            cart = None
        grown = (
            cart is not None
            and cart.continued
            and (cart.quantity_of(ref) >= claimed.baseline + claimed.line.quantity)
        )
        if grown:
            assert cart is not None
            return await self._record(key, claimed, "applied", cart, catalog)
        await self._record(key, claimed, "unknown", None, catalog)
        detail = "not in the cart yet" if cart is not None else "the cart could not be read"
        return Confirmation("unknown", claimed.line, detail=detail)

    async def _record(
        self,
        key: SessionKey,
        claimed: CartProposal,
        effect: Literal["applied", "unknown"],
        cart: ProviderCart | None,
        catalog: CatalogService,
    ) -> Confirmation:
        mirror = mirror_cart(cart, catalog) if cart is not None else None

        def record(session: Session) -> Session:
            found = _find(session, claimed.proposal_id)
            if found is None:
                return session
            done = found.model_copy(update={"effect": effect})  # effect_at: the send time
            return _replace(session, done, cart=mirror)

        await self._sessions.update(key, record)
        if effect == "applied":
            return Confirmation("added", claimed.line, mirror)
        return Confirmation("unknown", claimed.line)


def _find(session: Session, proposal_id: str) -> CartProposal | None:
    return next((p for p in session.proposals if p.proposal_id == proposal_id), None)


def _replace(session: Session, proposal: CartProposal, *, cart: Cart | None = None) -> Session:
    proposals = tuple(
        proposal if p.proposal_id == proposal.proposal_id else p for p in session.proposals
    )
    update: dict[str, object] = {"proposals": proposals}
    if cart is not None:
        update["cart"] = cart
    return session.model_copy(update=update)


def _digest(cart_id: str) -> str:
    """Which cart, without keeping anything that names it to the shop."""
    return hashlib.sha256(cart_id.encode()).hexdigest()[:16]


def _ref(catalog: CatalogService, line: CartLine) -> ItemRef | None:
    product = catalog.find(line.product_id)
    if product is None:
        return None
    variant = next((v for v in product.variants if v.sku == line.sku), None)
    return ref_for(product, variant)


def mirror_cart(cart: ProviderCart, catalog: CatalogService) -> Cart:
    """The shop cart as the session's copy (what the widget and get_cart show)."""
    names: dict[ItemRef, tuple[Product, Variant | None]] = {}
    for product in catalog.catalog.products:
        for variant in product.variants:
            if (ref := ref_for(product, variant)) is not None:
                names[ref] = (product, variant)
        if not product.variants and (ref := ref_for(product, None)) is not None:
            names[ref] = (product, None)
    lines = []
    for item in cart.lines:
        options: dict[str, str] = {}
        known = names.get(item.ref)
        if known is None:  # in the cart but not in our catalog: as the shop names it
            product_id, sku, name = f"WC-{item.ref.product}", item.sku, item.name
        else:
            product_id, name, sku = known[0].id, known[0].name.en, known[0].id
            if known[1] is not None:
                sku, options = known[1].sku, known[1].options
        lines.append(
            CartLine(
                product_id=product_id,
                sku=sku or product_id,
                name=name,
                options=options,
                quantity=max(item.quantity, 1),
                unit_price=item.unit_price,
            )
        )
    return Cart(lines=tuple(lines))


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
            # A shop's size slug ("512-gb", "1-tb") is also named by its plain size ("512", "1024").
            size = size_gb(value)
            for spelling in (value, str(size)) if size is not None else (value,):
                if f"-{spelling}-" in rest:
                    chosen[axis] = value
                    rest = rest.replace(f"-{spelling}-", "-", 1)
                    break
            if axis in chosen:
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
