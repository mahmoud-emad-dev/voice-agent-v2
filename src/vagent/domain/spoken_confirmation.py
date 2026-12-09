"""A spoken (or typed) order confirmation, decided in code from the visitor's own words.

The agent reads the final summary and asks one question ("Shall I place the order for X?").
Only the visitor's next turn can answer it, and only when that turn is a confirmation and
nothing else: an explicit one ("confirm the order", "أكد الطلب", "اطلب") or a bare yes. A
question, a change, a negation, any other word, low speech-recognition confidence or a late
answer is not a confirmation: no order, the question is asked again. The model's own text
never counts; it only relays the visitor's turn to this check. A cart offer, which is easily
undone, allows one thing more: a question mark speech recognition put after the yes.
"""

import re
import unicodedata
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict

ANSWER_WITHIN = timedelta(seconds=60)
MIN_ASR_CONFIDENCE = 0.75

Verdict = Literal["explicit", "bare_yes", "unclear"]

_YES = {
    *("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "please", "definitely"),
    *("نعم", "ايوه", "ايوا", "اي", "ايه", "تمام", "طيب", "اكيد", "يلا", "اوكي"),
}
_CONFIRM = {
    *("confirm", "confirmed", "place", "order"),
    *("اكد", "اكدي", "اكده", "اطلب", "اطلبه", "اطلبي", "ثبت", "ثبته", "الطلب"),
}
# Filler that may come with a confirmation; any word outside these makes the turn unclear.
_FILLER = {
    *("the", "it", "my", "go", "ahead", "and", "now", "do", "that", "thanks", "thank", "you"),
    *("لو", "سمحت", "من", "فضلك", "شكرا", "خلاص", "و"),
}
_VERBS = {"confirm", "confirmed", "place", "اكد", "اكدي", "اكده", "اطلب", "اطلبه", "اطلبي"}
_VERBS |= {"ثبت", "ثبته"}


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[\u064b-\u0652\u0670\u0640]", "", text)  # tashkeel, tatweel
    text = re.sub(r"[أإآ]", "\u0627", text).replace("ى", "ي").replace("ة", "\u0647")  # alef, heh
    return re.findall(r"[\w']+", text)


# Adding an offered product to the cart (a reversible effect): "add it", "ضيفه للسلة".
_ADD = {
    *("add", "to", "in", "cart", "bag", "basket"),
    *("ضيف", "ضيفه", "ضيفها", "ضيفو", "اضيف", "اضيفه", "اضف", "اضفه", "اضفها", "حط", "حطه"),
    *("حطها", "السله", "للسله", "بالسله", "في", "عربه", "العربه", "للعربه"),
    # Speaking to a woman, and how live transcripts spell a spoken "أضفه" ("أضافه").
    *("ضيفي", "ضيفيه", "ضيفيها", "حطي", "حطيه", "حطيها", "اضافه", "اضافها"),
}
_ADD_VERBS = {"add", *(w for w in _ADD if w.startswith(("ض", "اض", "حط")))}
# A plain yes, without the words that also open a question ("ok?", "تمام؟").
_LEADING_YES = {"yes", "yeah", "yep", "yup", "نعم", "ايوه", "ايوا", "اي", "ايه"}


def _without_misheard_mark(text: str) -> str:
    """Speech recognition writes a rising "ايه، ضيفها" as "ايه؟ ضيفها.": one mark right after a
    leading yes that an add verb follows at once is dropped. Any other mark still stands."""
    before, mark, after = re.sub("؟", "?", text).partition("?")
    yes, rest = _words(before), _words(after)
    misheard = mark and len(yes) == 1 and yes[0] in _LEADING_YES and rest[:1]
    return f"{before} {after}" if misheard and rest[0] in _ADD_VERBS else text


def classify(
    text: str, asr_confidence: float | None = None, *, offer: Literal["order", "cart"] = "order"
) -> Verdict:
    """What the visitor's turn is, as an answer to the order question (or, `offer="cart"`,
    to "shall I add it to your cart?")."""
    if asr_confidence is not None and asr_confidence < MIN_ASR_CONFIDENCE:
        return "unclear"
    if offer == "cart":  # reversible; an order keeps the strict rule
        text = _without_misheard_mark(text)
    if "?" in text or "؟" in text:
        return "unclear"
    words = _words(text)
    known = _YES | _FILLER | (_ADD if offer == "cart" else _CONFIRM)
    if not words or len(words) > 8 or any(w not in known for w in words):
        return "unclear"
    if any(w in (_ADD_VERBS if offer == "cart" else _VERBS) for w in words):
        return "explicit"
    if all(w in _YES for w in words) and len(words) <= 3:
        return "bare_yes"
    return "unclear"


class ReadOut(BaseModel):
    """The summary the agent read and the question it asked, bound to one order revision."""

    model_config = ConfigDict(frozen=True)

    revision: str
    payment_method: str
    total: float
    currency: str | None
    asked_at: datetime
    asked_in: str  # the visitor's words of the turn that asked: an answer is a later turn
    # Later turns in which the same order was read out again: the visitor heard it there
    # too, so those turns are not "something else said in between".
    asked_again_in: tuple[str, ...] = ()
    key: str  # the idempotency key of this confirmation (a repeat places nothing new)


Refusal = Literal["no_question", "same_turn", "not_next_turn", "late", "unclear", "changed"]


def check_answer(
    readout: ReadOut | None,
    words: str,
    asr_confidence: float | None,
    now: datetime,
    later_visitor_turns: list[str],
) -> Refusal | None:
    """None when `words` confirm this read-out; else why not. `later_visitor_turns`: the
    visitor's stored messages since the question was asked (the asking turn's own may be
    among them)."""
    if readout is None:
        return "no_question"
    return check_reply(
        readout.asked_at,
        readout.asked_in,
        words,
        asr_confidence,
        now,
        later_visitor_turns,
        asked_again_in=readout.asked_again_in,
    )


def check_reply(
    asked_at: datetime,
    asked_in: str,
    words: str,
    asr_confidence: float | None,
    now: datetime,
    later_visitor_turns: list[str],
    offer: Literal["order", "cart"] = "order",
    asked_again_in: tuple[str, ...] = (),
) -> Refusal | None:
    """None when `words` answer yes to the question asked at `asked_at` in the visitor turn
    `asked_in` (check_answer); a cart offer uses the same rule with its own words."""
    if now - asked_at > ANSWER_WITHIN:
        return "late"
    if any(t != asked_in and t not in asked_again_in for t in later_visitor_turns):
        return "not_next_turn"
    if words == asked_in and not later_visitor_turns:
        return "same_turn"
    if classify(words, asr_confidence, offer=offer) == "unclear":
        return "unclear"
    return None
