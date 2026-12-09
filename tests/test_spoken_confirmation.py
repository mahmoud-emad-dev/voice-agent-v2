"""A spoken order confirmation: decided from the visitor's own next turn, bound to the
revision that was read out, placed once (domain/spoken_confirmation, CheckoutService)."""

from datetime import timedelta

import pytest

from tests.test_checkout import SCOPE, FakeShop
from vagent.adapters.outbound.commerce.woocommerce import checkout_view
from vagent.application.checkout import CheckoutService, PlaceResult
from vagent.domain.spoken_confirmation import classify

pytestmark = pytest.mark.anyio

ASKED_IN = "I want to finish my order"


@pytest.mark.parametrize(
    ("words", "verdict"),
    [
        ("Confirm the order", "explicit"),
        ("yes, place it", "explicit"),
        ("أكّد الطلب", "explicit"),
        ("نعم أكد", "explicit"),
        ("اطلب", "explicit"),
        ("yes", "bare_yes"),
        ("ايه", "bare_yes"),
        ("تمام", "bare_yes"),
        # How a live transcript wrote "تمام، أكّد".
        ("تمام. تاكد.", "explicit"),
        ("تأكيد الطلب", "explicit"),
        ("ماشي أكده", "explicit"),
        ("تأكد", "unclear"),  # alone: "make sure"
        ("تمام تأكد من العنوان", "unclear"),
        ("تأكد الطلب؟", "unclear"),
        ("ماشي", "unclear"),
        ("yes but make it three", "unclear"),
        ("yes, what is the delivery time?", "unclear"),
        ("don't confirm the order", "unclear"),
        ("no", "unclear"),
        ("", "unclear"),
    ],
)
def test_only_a_turn_that_is_nothing_but_a_confirmation_counts(words: str, verdict: str) -> None:
    assert classify(words) == verdict


def test_a_question_mark_after_the_yes_is_forgiven_for_the_cart_only() -> None:
    assert classify("ايه؟ ضيفها.", offer="cart") == "explicit"
    assert classify("ايه؟ ضيفها.", asr_confidence=0.4, offer="cart") == "unclear"
    for words in ("ايه؟ أكد الطلب", "نعم؟ اطلب", "yes? confirm the order", "ايه؟ ضيفها."):
        assert classify(words) == "unclear", words  # an order: never


def test_low_speech_recognition_confidence_is_never_a_confirmation() -> None:
    assert classify("confirm the order", asr_confidence=0.4) == "unclear"
    assert classify("confirm the order", asr_confidence=0.95) == "explicit"


async def _asked() -> tuple[FakeShop, CheckoutService]:
    shop, service = FakeShop(), CheckoutService()
    service.note_payment("cart-token", "cod")
    assert service.read_out("cart-token", checkout_view(shop.cart), ASKED_IN) is not None
    return shop, service


async def _answer(
    shop: FakeShop, service: CheckoutService, words: str, later: list[str] | None = None
) -> PlaceResult:
    return await service.place_spoken(
        shop,
        "cart-token",
        scope=SCOPE,
        words=words,
        asr_confidence=None,
        later_visitor_turns=[ASKED_IN] if later is None else later,
    )


async def test_explicit_confirmation_places_the_read_out_order() -> None:
    shop, service = await _asked()
    done = await _answer(shop, service, "نعم أكّد الطلب")
    assert done.status == "placed" and done.order and done.order.order_id == "101"
    assert shop.orders == 1


async def test_a_bare_yes_to_the_question_places_it() -> None:
    shop, service = await _asked()
    assert (await _answer(shop, service, "yes")).status == "placed"


async def test_an_ambiguous_answer_places_nothing_and_needs_a_new_read_out() -> None:
    shop, service = await _asked()
    first = await _answer(shop, service, "yes, but is delivery free?")
    assert first.status == "not_confirmed" and first.detail == "unclear"
    again = await _answer(shop, service, "confirm the order")
    assert again.detail == "no_question" and shop.orders == 0


async def test_a_misheard_word_asks_the_question_again_and_the_next_answer_counts() -> None:
    shop, service = await _asked()
    first = await _answer(shop, service, "deact")
    assert first.detail == "misheard" and shop.orders == 0
    done = await _answer(shop, service, "تمام، أكيد", [ASKED_IN, "deact"])
    assert done.status == "placed" and shop.orders == 1


@pytest.mark.parametrize(
    "words", ["لا", "cancel", "الغي الطلب", "شكرا", "وش؟", "بس لحظة", "make it 3"]
)
async def test_words_that_mean_something_else_close_the_question(words: str) -> None:
    shop, service = await _asked()
    assert (await _answer(shop, service, words)).detail == "unclear"
    assert (await _answer(shop, service, "yes", [ASKED_IN, words])).detail == "no_question"
    assert shop.orders == 0


async def test_a_change_after_the_read_out_makes_it_stale() -> None:
    shop, service = await _asked()
    await service.change(shop, "cart-token", "set_quantity", "k1", 3)
    assert (await _answer(shop, service, "confirm the order")).status == "stale"
    shop, service = await _asked()
    service.note_payment("cart-token", "cheque")  # the payment switched in the checkout
    assert (await _answer(shop, service, "confirm the order")).detail == "changed"
    assert shop.orders == 0


async def test_a_late_or_not_next_answer_places_nothing() -> None:
    shop, service = await _asked()
    readout = service.readout("cart-token")
    assert readout is not None
    service._readouts[next(iter(service._readouts))] = readout.model_copy(
        update={"asked_at": readout.asked_at - timedelta(seconds=61)}
    )
    assert (await _answer(shop, service, "confirm the order")).detail == "late"
    shop, service = await _asked()
    later = [ASKED_IN, "what colours does it come in"]
    assert (await _answer(shop, service, "yes", later)).detail == "not_next_turn"
    assert shop.orders == 0


async def test_a_double_confirmation_places_one_order() -> None:
    shop, service = await _asked()
    first = await _answer(shop, service, "confirm the order")
    second = await _answer(shop, service, "confirm the order")
    assert first.status == second.status == "placed" and shop.orders == 1
    assert first.order and second.order and first.order.order_id == second.order.order_id


async def test_reading_the_same_order_out_again_keeps_the_question_they_answer() -> None:
    shop, service = await _asked()
    first = service.readout("cart-token")
    # "Confirm the order" in the next turn: the model reviews once more, then confirms.
    again = service.read_out("cart-token", checkout_view(shop.cart), "confirm the order")
    assert first and again  # the same question, not a new one asked in this very turn
    assert (again.key, again.asked_in) == (first.key, first.asked_in)
    assert (await _answer(shop, service, "confirm the order")).status == "placed"


async def test_after_review_it_again_the_next_yes_answers_the_order_read_out() -> None:
    shop, service = await _asked()
    service.read_out("cart-token", checkout_view(shop.cart), "review it again")
    later = [ASKED_IN, "review it again"]
    assert (await _answer(shop, service, "yes, confirm the order", later)).status == "placed"
    # Something else said in between still needs the question asked again.
    shop, service = await _asked()
    service.read_out("cart-token", checkout_view(shop.cart), "review it again")
    later = [ASKED_IN, "review it again", "does it come in blue"]
    assert (await _answer(shop, service, "yes", later)).detail == "not_next_turn"
    assert shop.orders == 0


async def test_a_misheard_answer_is_asked_again_without_reading_the_order_again() -> None:
    shop, service = await _asked()
    view = checkout_view(shop.cart)
    # Reviewed twice in the asking turn: not heard yet, so still the whole order.
    twice = service.read_out("cart-token", view, ASKED_IN)
    assert twice is not None and not twice.heard

    assert (await _answer(shop, service, "deact")).status == "not_confirmed"
    again = service.read_out("cart-token", view, "deact")
    assert again is not None and again.heard and shop.orders == 0
    # The short question is a real one: the next clear answer places the order.
    placed = await _answer(shop, service, "confirm the order", later=["deact"])
    assert placed.status == "placed" and shop.orders == 1


async def test_a_changed_order_is_read_out_as_a_new_question() -> None:
    shop, service = await _asked()
    first = service.readout("cart-token")
    await service.change(shop, "cart-token", "set_quantity", "k1", 3)
    again = service.read_out("cart-token", checkout_view(shop.cart), "make it three")
    assert again is not None and first is not None and again.revision != first.revision
    assert not again.heard  # another order: its items and total are read


# Examples: what is meant, not which words or marks.
CLEAR = "إيه، ضيفها.|أيوه، ضيفها.|أكيد، ضيفه.|تمام، حطه بالسلة.|خلاص، أضفها.|Yes, add it.|Go ahead."
CLEAR += "|إيه، ضيفها؟|ايه؟ ضيفها؟|تمام حطه بالسلة؟|اه ضيفها|زين ضيفها|يا ليت تضيفها|ايه اضيفها"  # noqa: RUF001
CLEAR += "|sure, put it in the cart|نعم أضفه إلى السلة لو سمحت|ايه ضيفها عشان الدوام"
# Ordinary spellings of the same yes, as speech recognition or a visitor writes them.
CLEAR += "|نعم، ضفها للسلة.|ضفها|ايه ضفه|ضفهم للسلة|ظيفها|أيوه، وضيفها|ضيفوها|ضيفهالي|حطوها بالسلة"
CLEAR += "|نعم أبيها|أبغاها|إيه أريدها|تمام باخذها|ايييه ضيفها|نعمممم|yesss|تم|أوكيه"
UNSURE = "إيه؟|وش؟|كيف؟|أضيفها؟|تقصد أضيفها؟|لحظة.|يمكن.|مدري.|لا تضيفها|ايه بس غير اللون|خلاص|شكرا"
UNSURE += "|ايه ضيفها بس بكم|ضيف الثاني|ايه ضيف اثنين|ايه ضيف 3|ايه ضيف السماعة|لا ضيفها بعدين"
UNSURE += "|should I add it?|add it? how much is it?|ايه ضيفها لحظة|yes add it but in black|ضيفها؟"
UNSURE += "|لا تضفها|ما أبيها|مابيها|نعم مابيها|لاتضيفها|أبيها؟|أبيها بكم|ضفها؟|أبي|أبيها بعدين"
UNSURE += "|إيه ضفها بس كم|أبي غيرها|لا ما أبغاها|شيلها|احذفها"


def test_a_cart_answer_is_understood_by_what_it_means() -> None:
    for words in CLEAR.split("|"):
        assert classify(words, offer="cart", fixed=True) != "unclear", words
        assert classify(words) == "unclear", words  # none of them places an order
    for words in UNSURE.split("|"):
        assert classify(words, offer="cart", fixed=True) == "unclear", words


def test_a_word_more_is_no_yes_when_the_product_has_options_and_its_own_name_is() -> None:
    assert classify("نعم، ضفها للسلة.", offer="cart", fixed=False) == "explicit"
    assert classify("أبيها بالأسود", offer="cart", fixed=False) == "unclear"
    assert classify("ايه ضيفها بالأسود", offer="cart", fixed=False) == "unclear"
    assert classify("ايه ضيف السماعة", offer="cart", name="السماعة Sony WH-1000XM6") == "explicit"
