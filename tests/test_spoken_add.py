"""A cart offer added by voice: one short yes in the visitor's next turn, decided in code."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import CartService
from vagent.application.interaction import InteractionDispatcher
from vagent.application.ports import ToolCall
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS, site_vocab
from vagent.application.tools.spec import ToolContext
from vagent.bootstrap import FIXTURE_DIR, load_catalogs, load_sites
from vagent.domain.catalog import PolicyBook
from vagent.domain.sessions import RecommendationSet, Scope, Session, SessionMessage
from vagent.domain.ui_commands import CartUpdated

CATALOG = load_catalogs(load_sites())["demo-electronics"]
POLICIES = PolicyBook.model_validate_json(
    (FIXTURE_DIR / "demo-electronics" / "policies.json").read_text(encoding="utf-8")
)
VOCAB = site_vocab(CATALOG, POLICIES)
ASK = "add the phone with 256"
pytestmark = pytest.mark.anyio


class Shop:
    def __init__(self) -> None:
        self.store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
        self.cart = CartService(self.store)

    async def turn(self, sess: Session, message: str, name: str, args: dict[str, Any]) -> Any:
        """One tool call in a turn whose visitor words are `message`; the turn's words are
        stored after it, as the turn service does."""
        sess = await self.store.get(sess.key.scope, sess.session_id) or sess
        ctx = ToolContext(
            site_id="demo-electronics",
            session=sess,
            lang="en",
            message=message,
            catalog=CATALOG,
            policies=POLICIES,
            cart=self.cart,
        )
        t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
        (reply,) = await t([ToolCall("c1", name, args)])
        said = SessionMessage(role="user", content=message, at=datetime.now(UTC))
        await self.store.append(sess.key, [said])
        return dict(reply.content), t.events

    async def offer(self) -> tuple[Session, str]:
        sess = await self.store.create(Scope(tenant_id="demo", site_id="demo-electronics"))
        offer, _ = await self.turn(
            sess, ASK, "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "256"}
        )
        assert offer["added_to_cart"] is False
        return sess, offer["proposal_id"]

    async def count(self, sess: Session) -> int:
        stored = await self.store.get(sess.key.scope, sess.session_id)
        assert stored is not None
        return stored.cart.count


# "إيه، أضافه": a live transcript's spelling of a spoken "أضفه".
ANSWERS = ["yes", "add it", "yes please add it to my cart", "ضيفه للسلة", "إيه، أضافه", "ضيفيه"]
# How a live transcript spelled a rising "ايه، ضيفها".
ANSWERS += ["ايه؟ ضيفها.", "yes? add it"]
ANSWERS += ["Aí,"]  # a spoken "اي" as a transcript wrote it


@pytest.mark.parametrize("answer", ANSWERS)
async def test_a_clear_yes_in_the_next_turn_adds_the_offer_once(answer: str) -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    added, events = await shop.turn(sess, answer, "confirm_add_to_cart", {"proposal_id": pid})
    again, _ = await shop.turn(sess, answer, "confirm_add_to_cart", {"proposal_id": pid})
    assert added["added_to_cart"] is True and added["quantity"] == 1
    assert [(e.kind, e.action) for e in events] == [("cart_edited", "add")]
    # The page gets a notice with the product, never the checkout.
    (notice,) = InteractionDispatcher(CATALOG, "SAR", None).on_events(events)
    assert isinstance(notice, CartUpdated) and notice.product_id == "NB-PH-001"
    # A second yes is not an answer to a new question: nothing is added twice.
    assert again["added_to_cart"] is False and again["reason"] == "not_next_turn"
    assert await shop.count(sess) == 1


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("yes, but is there a black one?", "unclear"),
        ("no", "unclear"),
        ("yes and also the watch", "unclear"),
        # Real questions, though they begin with a yes or hold an add word.
        ("ايه؟", "unclear"),
        ("ايه؟ وش قلت؟", "unclear"),
        ("ايه؟ لا تضيفها", "unclear"),
        ("ايه؟ للسلة", "unclear"),
        ("أضيفها؟", "unclear"),
        ("تقصد أضيفها؟", "unclear"),
        ("ضيفها؟", "unclear"),
    ],
)
async def test_anything_but_a_clear_yes_adds_nothing(answer: str, reason: str) -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    result, events = await shop.turn(sess, answer, "confirm_add_to_cart", {"proposal_id": pid})
    assert result["added_to_cart"] is False and result["reason"] == reason
    assert not events and await shop.count(sess) == 0


async def test_the_model_cannot_confirm_in_the_turn_that_offered() -> None:
    shop = Shop()
    sess = await shop.store.create(Scope(tenant_id="demo", site_id="demo-electronics"))
    ctx_words = "add it"  # the request itself is not the answer to "add it to your cart?"
    sess_now = await shop.store.get(sess.key.scope, sess.session_id)
    assert sess_now is not None
    ctx = ToolContext(
        site_id="demo-electronics",
        session=sess_now,
        lang="en",
        message=ctx_words,
        catalog=CATALOG,
        policies=POLICIES,
        cart=shop.cart,
    )
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    (offer,) = await t(
        [ToolCall("c1", "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "256"})]
    )
    pid = dict(offer.content)["proposal_id"]
    fresh = await shop.store.get(sess.key.scope, sess.session_id) or sess_now
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(replace(ctx, session=fresh), VOCAB)
    (reply,) = await t([ToolCall("c2", "confirm_add_to_cart", {"proposal_id": pid})])
    assert dict(reply.content)["added_to_cart"] is False
    assert dict(reply.content)["reason"] == "same_turn"
    assert await shop.count(sess) == 0


async def test_a_later_turn_or_no_open_offer_adds_nothing() -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    # The visitor moved on (a turn in between): an old offer needs a new question.
    await shop.turn(sess, "what about headphones", "get_cart", {})
    late, _ = await shop.turn(sess, "yes", "confirm_add_to_cart", {"proposal_id": pid})
    assert late["reason"] == "not_next_turn"
    # Nothing was ever offered: a yes adds nothing, whatever id the model sends.
    fresh = Shop()
    nothing = await fresh.store.create(Scope(tenant_id="demo", site_id="demo-electronics"))
    none, _ = await fresh.turn(
        nothing, "yes", "confirm_add_to_cart", {"proposal_id": "nope12345678"}
    )
    assert none["reason"] == "no_offer"
    assert await shop.count(sess) == 0


@pytest.mark.parametrize(
    ("between", "answer", "added"),
    [
        ("how much is it?", "yes, add it", True),
        ("كم سعره؟", "ايه ضيفه", True),
        ("how much is it?", "yes", False),  # a bare yes may answer whatever was asked there
        ("what about the Sony WH-1000XM3?", "yes, add it", False),  # which one?
    ],
)
async def test_a_yes_that_says_add_still_counts_after_one_question_about_it(
    between: str, answer: str, added: bool
) -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    await shop.turn(sess, between, "get_cart", {})
    result, _ = await shop.turn(sess, answer, "confirm_add_to_cart", {"proposal_id": pid})
    assert result["added_to_cart"] is added
    assert await shop.count(sess) == int(added)


async def test_a_yes_that_says_add_is_not_taken_two_turns_later() -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    for between in ("how much is it?", "is it new?"):
        await shop.turn(sess, between, "get_cart", {})
    result, _ = await shop.turn(sess, "yes, add it", "confirm_add_to_cart", {"proposal_id": pid})
    assert result["reason"] == "not_next_turn" and await shop.count(sess) == 0


async def test_a_yes_with_a_made_up_offer_id_answers_the_open_offer() -> None:
    # The model once sent an id it made up from the tool's name and the product.
    shop = Shop()
    sess, _ = await shop.offer()
    made_up = {"proposal_id": "propose_add_to_cart_NB-PH-001_1_"}
    added, _ = await shop.turn(sess, "yes, add it", "confirm_add_to_cart", made_up)
    assert added["added_to_cart"] is True and await shop.count(sess) == 1


async def test_a_yes_the_model_answers_with_a_fresh_offer_still_adds_the_earlier_one() -> None:
    shop = Shop()
    sess, _ = await shop.offer()
    again = {"product_id": "NB-PH-001", "variant": "256"}
    added, events = await shop.turn(sess, "yes", "propose_add_to_cart", again)
    assert added["added_to_cart"] is True and await shop.count(sess) == 1
    assert [e.kind for e in events] == ["cart_edited"]  # no second offer card
    # One more of a product now in the cart is a quantity edit, not a second offer.
    more, _ = await shop.turn(sess, "and one more of the phone", "propose_add_to_cart", again)
    assert more["added_to_cart"] is False and more["quantity_in_cart"] == 1


async def test_changing_an_offer_before_it_is_added_says_it_is_still_only_an_offer() -> None:
    shop = Shop()
    sess, _ = await shop.offer()
    three = {"product_id": "NB-PH-001", "variant": "256", "quantity": 3}
    offer, _ = await shop.turn(sess, "make it three", "propose_add_to_cart", three)
    assert offer["added_to_cart"] is False and offer["replaces_earlier_offer"] is True
    assert offer["quantity"] == 3 and await shop.count(sess) == 0


async def test_the_same_offer_still_waiting_is_not_offered_again() -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    again = {"product_id": "NB-PH-001", "variant": "256"}
    # Asked to check out with the offer pending: no second card, and nothing is added.
    result, events = await shop.turn(sess, "يلا نكمل الطلب", "propose_add_to_cart", again)
    assert result["proposal_id"] == pid and "do not offer it again" in result["note"]
    assert not events and await shop.count(sess) == 0


async def test_a_quantity_for_a_product_already_in_the_cart_is_not_a_new_offer() -> None:
    shop = Shop()
    sess, pid = await shop.offer()
    await shop.turn(sess, "yes", "confirm_add_to_cart", {"proposal_id": pid})
    # "make it three" offered as 3 more, and a yes, left 4: now nothing is offered or added.
    three = {"product_id": "NB-PH-001", "variant": "256", "quantity": 3}
    result, events = await shop.turn(sess, "make it three", "propose_add_to_cart", three)
    assert result["quantity_in_cart"] == 1 and "set_quantity" in result["note"]
    assert not events and await shop.count(sess) == 1
    # Another option of the same product is a new line: offered as usual.
    other = {"product_id": "NB-PH-001", "variant": "512"}
    offered, _ = await shop.turn(sess, "and the 512 too", "propose_add_to_cart", other)
    assert offered["added_to_cart"] is False and "proposal_id" in offered


async def asked_in_words(shop: Shop, question: str, shown: tuple[str, ...] = ()) -> Session:
    """A turn where the model asked about the charger in words only (no propose call);
    `shown`: the products that turn showed, kept as its recommendation set."""
    sess = await shop.store.create(Scope(tenant_id="demo", site_id="demo-electronics"))
    now = datetime.now(UTC)
    await shop.store.append(
        sess.key,
        [
            SessionMessage(role="user", content="add the Amazon Basics charger", at=now),
            SessionMessage(role="assistant", content=question, at=now),
        ],
    )
    if shown:
        made = RecommendationSet(set_id="R-t1", product_ids=shown, turn_id="t1", at_message=2)
        await shop.store.update(sess.key, lambda s: s.model_copy(update={"recommendation": made}))
    return sess


async def test_a_yes_to_an_offer_asked_only_in_words_adds_it() -> None:
    # Arabic: confirm with a made-up id and no offer ever made.
    shop = Shop()
    sess = await asked_in_words(shop, "لقيت شاحن أمازون بيسكس بقيمة ٩٩ ريال، أضيفه للسلة؟")
    made_up = {"proposal_id": "prop-NB-CH-005"}
    added, _ = await shop.turn(sess, "إيه، ضيفه", "confirm_add_to_cart", made_up)
    assert added["added_to_cart"] is True and await shop.count(sess) == 1
    # EN: the model offers on the yes (it would wait for another yes): the yes adds it.
    shop = Shop()
    sess = await asked_in_words(shop, "I found it for 99 SAR. Should I add it to your cart?")
    added, _ = await shop.turn(
        sess, "Yes, add it", "propose_add_to_cart", {"product_id": "NB-CH-005"}
    )
    assert added["added_to_cart"] is True and await shop.count(sess) == 1
    stored = await shop.store.get(sess.key.scope, sess.session_id)
    assert stored is not None and len(stored.proposals) == 1


async def test_a_yes_to_a_question_that_said_the_name_and_price_as_words_adds_it() -> None:
    # The reply spoke the name and the price as words, so neither matched
    # the catalog; the question's own turn showed the charger.
    spoken = "I found the Amazon charger for ninety-nine riyals. Should I add it to your cart?"
    shop = Shop()
    sess = await asked_in_words(shop, spoken, shown=("NB-CH-005", "NB-CH-001"))
    added, _ = await shop.turn(
        sess, "Yes, add it", "propose_add_to_cart", {"product_id": "NB-CH-005"}
    )
    assert added["added_to_cart"] is True and await shop.count(sess) == 1
    # Shown in an earlier turn only, and the question says no price: an offer, as before.
    spoken = "The Amazon one is a good charger. Should I add it to your cart?"
    shop = Shop()
    sess = await asked_in_words(shop, spoken, shown=("NB-CH-005",))
    await shop.store.append(
        sess.key,
        [
            SessionMessage(role="user", content="and is it fast?", at=datetime.now(UTC)),
            SessionMessage(role="assistant", content=spoken, at=datetime.now(UTC)),
        ],
    )
    offer, _ = await shop.turn(
        sess, "Yes, add it", "propose_add_to_cart", {"product_id": "NB-CH-005"}
    )
    assert offer["added_to_cart"] is False and await shop.count(sess) == 0


async def test_no_add_without_a_question_about_that_product_or_a_clear_yes() -> None:
    shop = Shop()
    # Said, not asked: "add it" makes an offer with its card, as before.
    sess = await asked_in_words(shop, "It costs 99 SAR.")
    offer, _ = await shop.turn(sess, "add it", "propose_add_to_cart", {"product_id": "NB-CH-005"})
    assert offer["added_to_cart"] is False and offer["proposal_id"]
    # Asked about another price, or answered unclearly: nothing.
    for question, words in (
        ("I found it for 120 SAR. Should I add it?", "yes, add it"),
        ("I found it for 99 SAR. Should I add it?", "hmm, maybe later"),
    ):
        shop = Shop()
        sess = await asked_in_words(shop, question)
        got, _ = await shop.turn(
            sess, words, "confirm_add_to_cart", {"proposal_id": "prop-NB-CH-005"}
        )
        assert got["added_to_cart"] is False and await shop.count(sess) == 0


@pytest.mark.parametrize(
    ("question", "words", "added"),
    [
        # Black was added after "which colour?".
        ("It comes in 256 GB and 512 GB. Which one do you want?", "yes, add it", False),
        ("Samsung Galaxy S23 Ultra, which size?", "yes, add it", False),
        ("Shall I add the Samsung Galaxy S23 Ultra 512 GB?", "yes, add it", False),  # not 256
        ("Shall I add the Samsung Galaxy S23 Ultra 256 GB?", "yes, add it", True),
    ],
)
async def test_a_question_about_the_option_offers_none(
    question: str, words: str, added: bool
) -> None:
    shop = Shop()
    sess = await asked_in_words(shop, question, shown=("NB-PH-001",))
    asked = {"product_id": "NB-PH-001", "variant": "256"}
    got, _ = await shop.turn(sess, words, "propose_add_to_cart", asked)
    assert got["added_to_cart"] is added and await shop.count(sess) == int(added)


async def test_a_yes_adds_the_product_the_question_was_about_not_the_one_the_model_passes() -> None:
    # Typed: "add Halden Aqua, 120?" "yes, add it", and the model
    # offered the other perfume it had recommended.
    shop = Shop()
    two = ("NB-PH-001", "NB-CH-005")
    sess = await asked_in_words(shop, "تبي نضيف الشاحن بسعر 99 ريال للسلة؟", shown=two)
    wrong = {"product_id": "NB-PH-001"}
    added, _ = await shop.turn(sess, "إيه ضيفه", "propose_add_to_cart", wrong)
    assert added["added_to_cart"] is True and added["name"].startswith("Amazon")
    assert await shop.count(sess) == 1
    # The visitor names the other one, or the question was about both: no such reading.
    for question, words in (
        ("تبي نضيف الشاحن بسعر 99 ريال للسلة؟", "yes, add the Galaxy S23 Ultra 256"),
        ("Which one shall I add?", "yes, add it"),
    ):
        shop = Shop()
        sess = await asked_in_words(shop, question, shown=two)
        got, _ = await shop.turn(sess, words, "propose_add_to_cart", wrong | {"variant": "256"})
        assert got["added_to_cart"] is False and await shop.count(sess) == 0


async def test_a_yes_to_an_open_offer_confirms_it_whatever_the_model_offers_now() -> None:
    shop = Shop()
    sess, _ = await shop.offer()
    asked = SessionMessage(role="assistant", content="Shall I add it?", at=datetime.now(UTC))
    await shop.store.append(sess.key, [asked])
    other = {"product_id": "NB-CH-005"}
    added, _ = await shop.turn(sess, "yes, add it", "propose_add_to_cart", other)
    assert added["added_to_cart"] is True and "Galaxy" in added["name"]


async def _reply(shop: Shop, sess: Session, text: str) -> None:
    said = SessionMessage(role="assistant", content=text, at=datetime.now(UTC))
    await shop.store.append(sess.key, [said])


@pytest.mark.parametrize(
    "asked_again", ["Shall I add the Samsung Galaxy S23 Ultra to your cart?", "Sorry?"]
)
async def test_an_offer_asked_again_after_misheard_turns_is_not_asked_for_ever(
    asked_again: str,
) -> None:
    """Two misheard turns after the offer, then every yes was refused."""
    shop = Shop()
    sess, pid = await shop.offer()
    for noise in ("Addison", "A, nu e frumos."):
        await shop.turn(sess, noise, "confirm_add_to_cart", {"proposal_id": pid})
        await _reply(shop, sess, asked_again)
    first, _ = await shop.turn(sess, "تمام،", "confirm_add_to_cart", {"proposal_id": pid})
    if not first["added_to_cart"]:
        assert "Shall I add" in first["ask"]
        await _reply(shop, sess, asked_again)
        # The very words of the turn that asked again: still an answer to it.
        added, _ = await shop.turn(sess, "تمام،", "confirm_add_to_cart", {"proposal_id": pid})
        assert added["added_to_cart"] is True
    assert await shop.count(sess) == 1


async def test_a_late_yes_is_asked_once_more_and_then_adds() -> None:
    shop = Shop()
    sess, pid = await shop.offer()

    def long_ago(s: Session) -> Session:
        old = datetime.now(UTC) - timedelta(minutes=3)
        renewed = tuple(p.model_copy(update={"created_at": old}) for p in s.proposals)
        return s.model_copy(update={"proposals": renewed})

    await shop.store.update(sess.key, long_ago)
    late, _ = await shop.turn(sess, "ايوه ضيفه", "confirm_add_to_cart", {"proposal_id": pid})
    assert late["reason"] == "late" and late["ask"]
    added, _ = await shop.turn(sess, "ايوه ضيفه", "confirm_add_to_cart", {"proposal_id": pid})
    assert added["added_to_cart"] is True and await shop.count(sess) == 1


async def test_a_refusal_or_another_product_does_not_renew_the_offer() -> None:
    for said in ("no", "what about the Sony WH-1000XM3?"):
        shop = Shop()
        sess, pid = await shop.offer()
        refused, _ = await shop.turn(sess, said, "confirm_add_to_cart", {"proposal_id": pid})
        assert "ask" not in refused or refused["ask"] is None
        await _reply(shop, sess, "Anything else?")
        result, _ = await shop.turn(sess, "yes", "confirm_add_to_cart", {"proposal_id": pid})
        assert result["added_to_cart"] is False and await shop.count(sess) == 0


async def test_a_yes_met_by_the_same_offer_again_is_asked_once_and_then_adds() -> None:
    shop = Shop()
    sess, _ = await shop.offer()
    for between in ("how much is it?", "is it new?"):
        await shop.turn(sess, between, "get_cart", {})
    again = {"product_id": "NB-PH-001", "variant": "256"}
    waiting, _ = await shop.turn(sess, "تمام، ضيفه.", "propose_add_to_cart", again)
    assert waiting["added_to_cart"] is False and "Shall I add" in waiting["ask"]
    added, _ = await shop.turn(sess, "ايوه ضيفه.", "propose_add_to_cart", again)
    assert added["added_to_cart"] is True and await shop.count(sess) == 1
