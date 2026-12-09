"""How a turn changes the shopping state, and how the model reads it.

The state does not depend on a page: a typed turn without one and a voice reconnect see the
same subject, limits and recommendations. Older subjects stay as one line each, so "back to
the phones" has something to go back to.
"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from vagent.application.cart import OFFER_TTL
from vagent.application.interaction import recommended_in
from vagent.application.page_context import NAME_CHARS, SALIENT_TURNS, RecentSet, recommended_lines
from vagent.application.services.catalog import CatalogService, normalize
from vagent.application.tools.runner import ToolExecution
from vagent.domain.events import ProductsFound, ProductViewed
from vagent.domain.page import CheckoutState, PageState
from vagent.domain.sessions import Session
from vagent.domain.shopping import (
    MAX_DISCUSSED,
    MAX_FACTS_CHARS,
    MAX_SETS,
    Constraints,
    Discussed,
    ShoppingState,
    TopicSet,
)

SHOWN_IDS = 3  # of an older subject
SHOWN_DETAILS = 4  # products whose facts are repeated to the model: the last ones read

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
    known = {d.product_id: d.facts for d in state.discussed}
    read: dict[str, str] = {}
    for call in done:
        for pid, facts in _compared(call.result or {}).items():
            # A comparison's few rows never replace the whole details of a product.
            read[pid] = read.get(pid) or known.get(pid) or facts
        for event in call.events:
            if isinstance(event, ProductViewed):
                read[event.product_id] = _lasting_facts(call.result or {})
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
        # Two sets per subject: the latest, which "the second one" means, and the first, for
        # "back to the first phone you said" after another was suggested for someone else.
        first = next((s for s in sets if s.topic_id == topic), None)
        sets = (*(s for s in sets if s.topic_id != topic or s is first), made)[-MAX_SETS:]
    discussed = state.discussed
    for pid, facts in read.items():
        entry = Discussed(
            product_id=pid,
            reason="details read",
            fact_refs=(f"details:{pid}@{turn_id}",),
            facts=facts,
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


def _lasting_facts(result: dict[str, object]) -> str:
    """What a product's details said that a later turn may still state, in one line."""
    specs, box, limits = result.get("specs"), result.get("in_box"), result.get("limits")
    parts = [f"{k}: {v}" for k, v in specs.items()] if isinstance(specs, dict) else []
    if isinstance(box, list) and box:
        parts.append(f"in the box: {', '.join(map(str, box))}")
    if isinstance(limits, list) and limits:
        parts.append(f"limit: {limits[0]}")
    if not parts and (summary := result.get("summary")):
        parts = [str(summary)]
    return _joined(parts)


def _compared(result: dict[str, object]) -> dict[str, str]:
    """What a comparison said of each of its products."""
    ids, rows = result.get("product_ids"), result.get("rows")
    if not isinstance(ids, list) or not isinstance(rows, list):
        return {}
    facts: dict[str, list[str]] = {str(i): [] for i in ids}
    for row in rows:
        for pid, value in zip(facts, row.get("values") or (), strict=False):
            if value and (label := row.get("label")):
                facts[pid].append(f"{label}: {value}")
    return {pid: _joined(parts) for pid, parts in facts.items() if parts}


def _joined(parts: Sequence[str]) -> str:
    kept: list[str] = []
    for part in (" ".join(p.split()) for p in parts):  # whole facts only: half of one misleads
        if len("; ".join([*kept, part])) <= MAX_FACTS_CHARS:
            kept.append(part)
    return "; ".join(kept)


def named_in(
    reply: str, calls: Sequence[ToolExecution], catalog: CatalogService, asked: str = ""
) -> list[str]:
    """The products this turn's calls verified that the reply names, in its order: the same
    ones the page lists, by name or by their own price, so "the first" is one product.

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
    named = recommended_in(reply, known, catalog, asked)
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
        named.insert(len(recommended_in(text[:at], known, catalog, asked)) + n, pid)
    return named


def render_shopping(
    session: Session, page: PageState | None, catalog: CatalogService | None
) -> str:
    """The state as the model reads it; empty when there is nothing to say.

    Only what the conversation's own words do not hold: product ids in the order they were
    recommended, the lasting facts of the last products read, an offer still waiting, the
    checkout step. Not the subject or the limits:
    they came from the model's searches, so "back to the phone" was read against "subject
    now: chargers" and a brand the model had tried became something the visitor asked for.
    """
    state = session.shopping or ShoppingState()
    now = _latest(state, state.topic_id)
    recent = None
    if now:
        ago = max(0, session.message_count - now.at_message) // 2
        recent = RecentSet(now.ordered_ids, ago) if ago <= SALIENT_TURNS else None
    lines = recommended_lines(recent, catalog)
    for made in reversed(state.recommendation_sets):
        if made is now and recent:
            continue
        names = ", ".join(_name(i, catalog) for i in made.ordered_ids[:SHOWN_IDS])
        if recent and now and made.topic_id == now.topic_id:
            lines.append(f"your first recommendation here ('back to the first one'): {names}")
        else:
            lines.append(f"recommended earlier for {made.topic_id or 'another subject'}: {names}")
    if lines:
        lines.insert(0, "which of these the visitor means now is in their own words, not here")
    if read := [d for d in state.discussed if d.facts][-SHOWN_DETAILS:]:
        lines.append(
            "product details you already read here, from the store: state them as they are. "
            "Their price, stock and options can change, and a fact missing here is not a no: "
            "read the product again for those:"
        )
        lines += [f"- {_name(d.product_id, catalog)}: {d.facts}" for d in reversed(read)]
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


def _name(product_id: str, catalog: CatalogService | None) -> str:
    product = catalog.find(product_id) if catalog else None
    return f"{product_id} {product.name.en[:NAME_CHARS]}" if product else product_id
