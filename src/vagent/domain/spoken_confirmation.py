"""A spoken (or typed) order confirmation, decided in code from the visitor's own words.

The agent reads the final summary and asks one question ("Shall I place the order for X?").
Only the visitor's next turn can answer it, and only when that turn is a confirmation and
nothing else: an explicit one ("confirm the order", "أكد الطلب", "اطلب") or a bare yes. A
question, a change, a negation, any other word, low speech-recognition confidence or a late
answer is not a confirmation: no order, the question is asked again. The model's own text
never counts; it only relays the visitor's turn to this check. A cart offer is easily undone,
so its answer is read more freely (see "The cart" below).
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
_VERBS |= {"ثبت", "ثبته", "اكدها", "اكدلي", "اعتمد", "اعتمده", "موافق"}
# How live transcripts write a spoken "أكّد" ("تأكد"). Alone it may mean "make sure", so it
# confirms only beside a yes or the word "order".
_HEARD_AS_CONFIRM = {"تاكد", "تاكيد"}
_CONFIRM |= _VERBS | _HEARD_AS_CONFIRM
# Agreement that confirms nothing by itself, only beside a word that does.
_BESIDE_CONFIRM = {"اه", "ماشي", "زين", "اوك"}  # noqa: RUF001


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[\u064b-\u0652\u0670\u0640]", "", text)  # tashkeel, tatweel
    text = re.sub(r"[أإآ]", "\u0627", text).replace("ى", "ي").replace("ة", "\u0647")  # alef, heh
    return re.findall(r"[\w']+", text)


# ---- The cart: a reversible effect, so the turn is understood more freely ----------------
#
# The model reads the meaning and asks for the add; this check then looks for what a yes
# cannot carry. Telling us to add ("ضيفها") is not asking whether we will ("أضيفها؟").
_CART_YES = _YES | {"اه", "اوك", "زين", "ماشي", "موافق", "absolutely", "alright"}  # noqa: RUF001
_CART_YES |= {"تم", "يس", "اوكيه", "ايواه", "يب"}
# A spoken "اي", "ايوه" or "تمام" that the transcript wrote in Latin letters ("Aí,").
_CART_YES |= {"aí", "ai", "ay", "aywa", "aiwa", "aywah", "tamam"}
# Beside a word that says to add these agree too; alone they may end the talk ("خلاص").
_AGREES = _CART_YES | {"خلاص", "go", "ليت", "ياليت", "ياريت", "ابيك"}
# Telling us to add, by the form of the verb and not by a list of spellings: "ضيفها", "ضفها",
# "أضفه", "ظيفيها", "وحطوها", "ضيفهالي"; or wanting the thing itself: "أبيها", "أبغاه", "باخذها".
# "أضيفها" (I add it) is not among them: said back to us it may be the question.
_TELLS = re.compile(
    r"add|put"
    r"|[وف]?(?:ا?[ضظ]ف|[ضظ]يف|حط)[يو]?ا?(?P<it>ه|ها|هم)?(?:لي|لنا)?"  # noqa: RUF001
    r"|[وف]?(?:ابي|ابغي|ابغا|اريد|عايز|عاوز|ب?اخذ|باخد|هاخد)(?P<wanted>ه|ها|هم)"  # noqa: RUF001
)
# "I add it", "you add it", and how live transcripts spell a spoken "أضفه" ("أضافه").
_SAYS_ADD = {
    *("اضيف", "اضيفه", "اضيفها", "اضافه", "اضافها", "تضيف", "تضيفه", "تضيفها", "تحطه", "تحطها"),
}
_CART_FILLER = {
    *_FILLER,
    *(
        "to",
        "in",
        "into",
        "cart",
        "bag",
        "basket",
        "this",
        "one",
        "them",
        "both",
        "just",
        "me",
        "for",
    ),
    *("السله", "للسله", "بالسله", "سله", "في", "الي", "عربه", "العربه", "للعربه", "بالعربه", "لي"),
    *("والله", "الله", "يا", "اخوي", "حبيبي", "هذا", "هذي", "هذه", "الحين", "معليش"),
}
# A refusal, a doubt, a change or another question: never a yes, whatever stands beside it.
_NOT_A_YES = {
    *("no", "not", "don't", "dont", "never", "but", "instead", "wait", "later", "maybe", "or"),
    *("how", "what", "why", "which", "when", "where", "should", "can", "could", "tomorrow"),
    *("other", "another", "second", "first", "two", "three", "four", "five", "without"),
    *("لا", "ما", "مو", "مب", "مش", "بدون", "بس", "لكن", "غير", "غيره", "غيرها", "بدل", "لو"),
    *("لحظه", "يمكن", "مدري", "بعدين", "بكره", "استني", "انتظر", "اصبر", "ولا", "او", "اذا"),
    *("كم", "بكم", "وش", "ايش", "ليش", "ليه", "كيف", "وين", "فين", "هل", "متي", "تقصد", "قصدك"),
    *("ثاني", "الثاني", "الثانيه", "الاول", "الاولي", "الثالث", "حبتين", "اثنين", "ثنتين"),
    *("ثلاثه", "ثلاث", "اربعه", "اربع", "خمسه", "خمس", "عشره"),
}
_MAX_OTHER_WORDS = 2


def _cart_answer(text: str, name: str, fixed: bool) -> Verdict:
    """The visitor's turn as an answer to "shall I add it to your cart?". `name`: the offered
    product's, whose words may be said. `fixed`: it has no options, so a word we do not know
    cannot be a change of colour or size."""
    # A drawn-out word ("ايييه", "yesss") is that word.
    words = [re.sub(r"(.)\1{2,}", r"\1", w) for w in _words(text)]
    # "لو سمحت" is a courtesy; any other "لو" is a condition.
    polite = {"لو"} if "سمحت" in words else set()
    if not words or len(words) > 12 or any(w in _NOT_A_YES - polite for w in words):
        return "unclear"
    agrees = any(w in _AGREES for w in words)
    told = [m for w in words if (m := _TELLS.fullmatch(w))]
    tells = bool(told)
    known = _AGREES | {m[0] for m in told} | _SAYS_ADD | _CART_FILLER
    known |= {w for w in _words(name) if not w.isdigit()}
    other = [w for w in words if w not in known]
    if "?" in text or "؟" in text:
        # Speech recognition puts a mark on a rising yes ("ايه، ضيفها؟"): the words decide.
        # A yes that tells us to add is one; "أضيفها؟" and "ايه؟" are what they look like.
        return "explicit" if agrees and tells and not other else "unclear"
    if tells or (agrees and any(w in _SAYS_ADD for w in words)):
        # Said about the offer itself ("ضيفها", "add it"), a stray word more changes nothing.
        about_it = "it" in words or any(m["it"] or m["wanted"] for m in told)
        spare = _MAX_OTHER_WORDS if fixed and agrees and about_it else 0
        if len(other) <= spare and not any(any(c.isdigit() for c in w) for w in other):
            return "explicit"
        return "unclear"
    plain = [w for w in words if w not in {"go", "ahead", "والله", "please"}]
    if len(words) <= 4 and all(w in _CART_YES for w in plain):
        return "bare_yes" if plain or {"go", "ahead"} <= set(words) else "unclear"
    return "unclear"


def classify(
    text: str,
    asr_confidence: float | None = None,
    *,
    offer: Literal["order", "cart"] = "order",
    name: str = "",
    fixed: bool = False,
) -> Verdict:
    """What the visitor's turn is, as an answer to the order question (or, `offer="cart"`,
    to "shall I add it to your cart?": see _cart_answer for `name` and `fixed`)."""
    if asr_confidence is not None and asr_confidence < MIN_ASR_CONFIDENCE:
        return "unclear"
    if offer == "cart":
        return _cart_answer(text, name, fixed)
    if "?" in text or "؟" in text:
        return "unclear"
    words = _words(text)
    known = _YES | _FILLER | _CONFIRM | _BESIDE_CONFIRM
    if not words or len(words) > 8 or any(w not in known for w in words):
        return "unclear"
    if any(w in _VERBS for w in words):
        return "explicit"
    agrees = any(w in _YES | _BESIDE_CONFIRM or w == "الطلب" for w in words)
    if agrees and any(w in _HEARD_AS_CONFIRM for w in words):
        return "explicit"
    if all(w in _YES for w in words) and len(words) <= 3:
        return "bare_yes"
    return "unclear"


_CALLS_IT_OFF = {"cancel", "stop", "enough", "الغ", "الغي", "الغيه", "الغاء", "كنسل", "وقف", "توقف"}


def misheard(text: str) -> bool:
    """A word or two that make no sense as an answer ("deact"): no question, refusal, doubt or
    change in it, so the question itself is asked once more, not the whole order."""
    words = _words(text)
    if not 0 < len(words) <= 3 or "?" in text or "؟" in text:
        return False
    understood = _NOT_A_YES | _CALLS_IT_OFF | _FILLER
    return not any(w in understood or any(c.isdigit() for c in w) for w in words)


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
    # This same order was read out moments ago: ask again, without its items and total.
    heard: bool = False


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
    name: str = "",
    fixed: bool = False,
) -> Refusal | None:
    """None when `words` answer yes to the question asked at `asked_at` in the visitor turn
    `asked_in` (check_answer); a cart offer uses the same rule with its own words."""
    if now - asked_at > ANSWER_WITHIN:
        return "late"
    if any(t != asked_in and t not in asked_again_in for t in later_visitor_turns):
        return "not_next_turn"
    if words == asked_in and not later_visitor_turns:
        return "same_turn"
    if classify(words, asr_confidence, offer=offer, name=name, fixed=fixed) == "unclear":
        return "unclear"
    return None
