"""How a turn changes the shopping state, and how the model reads it.

The state does not depend on a page: a typed turn without one and a voice reconnect see the
same subject, limits and recommendations. Older subjects stay as one line each, so "back to
the phones" has something to go back to.
"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from vagent.application.cart import OFFER_TTL
from vagent.application.interaction import mentioned
from vagent.application.page_context import NAME_CHARS, SALIENT_TURNS, RecentSet, recommended_lines
from vagent.application.services.catalog import CatalogService, normalize
from vagent.application.tools.runner import ToolExecution
from vagent.domain.events import ProductsFound, ProductViewed
from vagent.domain.page import CheckoutState, PageState
from vagent.domain.sessions import Session
from vagent.domain.shopping import (
    MAX_DISCUSSED,
    MAX_SETS,
    Constraints,
    Discussed,
    ShoppingState,
    TopicSet,
)

SHOWN_IDS = 3  # of an older subject
SHOWN_DETAILS = 5

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")  # noqa: RUF001
_NUMBER = re.compile(r"\d+(?:[,٬]\d{3})*(?:\.\d+)?")


def after_turn(
    state: ShoppingState,
    *,
    turn_id: str,
    words: str,
    calls: Sequence[ToolExecution],
    recommended: Sequence[str],
    at_message: int,
    page_rev: int | None,
    catalog: CatalogService,
) -> ShoppingState:
    """The state after a turn; the same object when the turn changed nothing."""
    done = [c for c in calls if c.status == "ok"]
    searches = [c.args for c in done if c.name == "search_products" and c.args]
    viewed = [e.product_id for c in done for e in c.events if isinstance(e, ProductViewed)]
    topic = _topic(searches, recommended, catalog) or state.topic_id
    constraints = state.constraints
    if topic != state.topic_id:  # back to an earlier subject: with its own limits
        earlier = _latest(state, topic)
        constraints = earlier.constraints if earlier else Constraints()
    for args in searches:
        constraints = _merged(constraints, args, _numbers(words))

    sets = state.recommendation_sets
    if recommended:
        made = TopicSet(
            set_id=f"R-{turn_id}",
            ordered_ids=tuple(recommended[:10]),
            topic_id=topic,
            turn_id=turn_id,
            page_rev=page_rev,
            at_message=at_message,
            constraints=constraints,
        )
        # One set per subject, the latest: an older one would only blur "the second one".
        sets = (*(s for s in sets if s.topic_id != topic), made)[-MAX_SETS:]
    discussed = state.discussed
    for pid in dict.fromkeys(viewed):
        entry = Discussed(
            product_id=pid, reason="details read", fact_refs=(f"get_product:{pid}@{turn_id}",)
        )
        discussed = (*(d for d in discussed if d.product_id != pid), entry)[-MAX_DISCUSSED:]
    changed = state.model_copy(
        update={
            "topic_id": topic,
            "constraints": constraints,
            "recommendation_sets": sets,
            "discussed": discussed,
        }
    )
    if changed == state:
        return state
    return changed.model_copy(update={"revision": state.revision + 1})


def named_in(reply: str, calls: Sequence[ToolExecution], catalog: CatalogService) -> list[str]:
    """The products this turn's calls verified that the reply names, in its order.

    Speech writes a model name its own way ("بوز كوايت كمفورت"), so a product whose details
    were read this turn also counts by its brand alone, when no other product explains it."""
    found: list[str] = []
    viewed: list[str] = []
    for event in (e for c in calls if c.status == "ok" for e in c.events):
        if isinstance(event, ProductsFound):
            found += event.product_ids
        elif isinstance(event, ProductViewed):
            viewed.append(event.product_id)
    known = [p for i in dict.fromkeys([*found, *viewed]) if (p := catalog.find(i))]
    named = mentioned(reply, known, catalog)
    explained = {p.brand for p in known if p.id in named}
    unnamed = [p for p in known if p.id in viewed and p.brand not in explained]
    text = f" {normalize(reply)} "
    by_brand = []
    for product in unnamed:
        cue = catalog.product_cue(product)
        spots = [text.find(f" {normalize(b)} ") for b in (cue.brand, *cue.brand_aliases)]
        at = min((s for s in spots if s >= 0), default=None)
        if at is not None and [p.brand for p in unnamed].count(product.brand) == 1:
            by_brand.append((at, product.id))
    for n, (at, pid) in enumerate(sorted(by_brand)):
        named.insert(len(mentioned(text[:at], known, catalog)) + n, pid)
    return named


def render_shopping(
    session: Session, page: PageState | None, catalog: CatalogService | None
) -> str:
    """The state as the model reads it; empty when there is nothing to say."""
    state = session.shopping or ShoppingState()
    lines = []
    if state.topic_id or _limits(state.constraints):
        asked = _limits(state.constraints)
        lines.append(
            f"subject now: {state.topic_id or 'open'}" + (f"; asked: {asked}" * bool(asked))
        )
    now = _latest(state, state.topic_id)
    recent = None
    if now:
        ago = max(0, session.message_count - now.at_message) // 2
        recent = RecentSet(now.ordered_ids, ago) if ago <= SALIENT_TURNS else None
    lines += recommended_lines(recent, catalog)
    for made in reversed(state.recommendation_sets):
        if made is now and recent:
            continue
        limits = _limits(made.constraints)
        names = ", ".join(_name(i, catalog) for i in made.ordered_ids[:SHOWN_IDS])
        asked = f" ({limits})" if limits else ""
        lines.append(
            f"recommended earlier for {made.topic_id or 'another subject'}{asked}: {names}"
        )
    if state.discussed:
        ids = ", ".join(d.product_id for d in state.discussed[-SHOWN_DETAILS:])
        lines.append(f"details read earlier (read again before stating a fact): {ids}")
    if offer := _open_offer(session):
        lines.append(offer)
    if page and page.checkout and page.checkout.open:
        lines.append(checkout_line(page.checkout))
    return "\n".join(lines)


def _open_offer(session: Session) -> str | None:
    """The last cart offer while it waits for a yes. A typed turn does not carry the results
    of the turn before, so without this line the model takes its own offer for an addition."""
    last = session.proposals[-1] if session.proposals else None
    if last is None or last.confirmed_with or datetime.now(UTC) - last.created_at > OFFER_TTL:
        return None
    item = ", ".join((last.line.name, *last.line.options.values()))
    return (
        f"cart offer waiting for their answer (proposal_id {last.proposal_id}): "
        f"{last.line.quantity} x {item}. Not in the cart, and nothing is ordered."
    )


def checkout_line(checkout: CheckoutState) -> str:
    """The guided checkout as the browser shows it: never the values typed into it."""
    if not checkout.open:
        return "checkout: not open"
    line = f"checkout on screen, step: {checkout.step or 'start'}"
    return line + (f"; still missing: {', '.join(checkout.missing)}" if checkout.missing else "")


def _topic(
    searches: Sequence[dict[str, object]], recommended: Sequence[str], catalog: CatalogService
) -> str | None:
    """The main section of what was searched, else of what was recommended."""
    slug = next((a["category"] for a in reversed(searches) if a.get("category")), None)
    if slug is None and recommended and (product := catalog.find(recommended[0])):
        slug = product.category
    parents = {c.slug: c.parent for c in catalog.catalog.categories}
    seen = set()
    while isinstance(slug, str) and parents.get(slug) and slug not in seen:
        seen.add(slug)
        slug = parents[slug]
    return slug if isinstance(slug, str) else None


def _latest(state: ShoppingState, topic: str | None) -> TopicSet | None:
    return next((s for s in reversed(state.recommendation_sets) if s.topic_id == topic), None)


def _merged(held: Constraints, args: dict[str, object], said: set[float]) -> Constraints:
    """A search's limits over the held ones. A price stays until the visitor says another:
    the model may search wider than they asked. The brand is the search's own: leaving it
    out is how a visitor's change of brand arrives."""
    update: dict[str, object] = {"brands": (args["brand"],) if args.get("brand") else ()}
    if args.get("category"):
        update["category"] = args["category"]
    if needs := tuple(str(args[k]) for k in ("use", "query") if args.get(k)):
        update["use_cases"] = needs
    for limit, name in (("price_min", "min_price"), ("price_max", "max_price")):
        if args.get(name) in said:
            update[limit] = args[name]
    made = held.model_copy(update=update)
    if made.price_min and made.price_max and made.price_min > made.price_max:
        stale = "price_min" if "price_max" in update else "price_max"
        made = made.model_copy(update={stale: None})
    return made


def _numbers(words: str) -> set[float]:
    found = _NUMBER.findall(words.translate(_DIGITS))
    return {float(re.sub(r"[,٬]", "", n)) for n in found}


def _limits(c: Constraints) -> str:
    out = [*c.brands]
    if c.price_min is not None:
        out.append(f"from {c.price_min:g}")
    if c.price_max is not None:
        out.append(f"up to {c.price_max:g}")
    return ", ".join([*out, *c.use_cases])


def _name(product_id: str, catalog: CatalogService | None) -> str:
    product = catalog.find(product_id) if catalog else None
    return f"{product_id} {product.name.en[:NAME_CHARS]}" if product else product_id
