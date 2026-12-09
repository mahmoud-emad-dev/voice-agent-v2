"""What a visitor needs of a product ("good camera", "for the gym", "woody"), judged on
published facts.

Each need names the facts that speak for it. A product scores only on what is stated about it:
a missing fact adds nothing and is reported as unknown, never as "no", and nothing is rated
that no source rates (more megapixels are not a better photo). The score orders one listing;
it is not a quality grade and is never shown as one.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from vagent.application.retrieval.text import normalize
from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import Product

_MAX_TOLD = 120  # enough of a sentence to repeat its point


@dataclass(frozen=True)
class Criterion:
    field: str  # a fact field or a criterion name (services/facts.py)
    prefer: Literal["stated", "more", "less"] = "stated"
    unit: str | None = None  # "more"/"less": numbers compare in this unit only
    says: str | None = None  # "stated": what the value must say (regex, English)
    weight: float = 1.0
    supports: bool = False  # orders products that have other evidence; is none on its own


@dataclass(frozen=True)
class Need:
    name: str
    words: str  # what asks for it: a regex on normalized text, matched from a word's start
    criteria: tuple[Criterion, ...]
    suits: str | None = None  # the shop page's own "who it is for" speaking for it
    told: str | None = None  # the shop's description speaking for it
    alone: bool = False  # only when nothing more is said: "best for photos" is about photos


# The makers' own top lines, by the published chip name.
_FAST_PHONE = r"8 Elite|A(?:19|20) Pro|Dimensity 9[4-9]|Tensor G5"
_FAST_COMPUTER = r"\bM[45]\b|Core Ultra [79]|Core i9|Ryzen AI 9"
_PERFUME = Criterion("product_type", says=r"perfume|mukhallat|oil", supports=True)


def _scent(name: str, words: str, says: str) -> Need:
    return Need(
        name,
        words,
        (
            Criterion("fragrance_family", says=says, weight=2),
            Criterion("notes", says=says),
            # Asked for a scent, a perfume comes before a mist or a set that shares it.
            _PERFUME,
        ),
    )


NEEDS = (
    Need(
        "camera",
        r"camera|photograph|for photos\b|taking photos|كاميرا|كاميره|تصوير|يصور|تصور",
        (
            Criterion("camera", says=r"telephoto|periscope|\dx", weight=2),
            Criterion("camera_telephoto", weight=2),
            Criterion("camera", says=r"ultra ?-?wide"),
            Criterion("camera_ultrawide"),
            Criterion("camera"),
            # Lens rows alone put a mid-range phone level with the makers' own best.
            Criterion("chip", says=_FAST_PHONE, supports=True),
        ),
        r"photo|camera|portrait|zoom",
        r"photograph|shoot a lot|camera-first|flagship cameras",
    ),
    Need(
        "battery",
        r"battery|بطاري|يصمد|تصمد",
        (
            Criterion("battery_life", "more", "h", weight=2),
            Criterion("battery_capacity", "more", "mAh", weight=2),
        ),
        r"battery|between charg|long day|all day",
    ),
    Need(
        "noise_cancelling",
        r"noise|anc\b|عزل|عازل|ضوضاء|ضجيج",
        (Criterion("noise_cancellation", weight=3),),
        # The same use in other words must not decide between products that all cancel noise.
        r"nois|isolation|\bquiet\b(?! room)",
    ),
    Need(
        "travel",
        r"travel|flight|plane|commut|سفر|طيار|رحل",
        (
            Criterion("noise_cancellation", weight=2),
            Criterion("battery_life", "more", "h"),
            Criterion("weight", "less", "g", supports=True),
        ),
        r"travel|flight|commut|trip|plane",
        r"travel|flight|commut|plane",
    ),
    Need(
        "sport",
        r"sport|gym|running|workout|رياض[هي]|نادي|جري|تمرين|تمارين",
        (
            Criterion("water_resistance", weight=2),
            Criterion("weight", "less", "g", supports=True),
        ),
        r"sport|gym|\brun(?:s|ner|ners|ning)?\b|workout|train(?:ing|er)|exercise|cycl",
        r"sport|\bgym|running|workout",
    ),
    Need(
        "gaming",
        r"gaming|games?\b|gamer|العاب|قيمنق|جيمنج|قيمر",
        (
            Criterion("refresh_rate", "more", "Hz", weight=2),
            Criterion("graphics", weight=2),
            Criterion("graphics", says=r"RTX (?:40[789]0|50[6-9]0|50-series)"),
            Criterion("chip", says=_FAST_PHONE, weight=2),
        ),
        r"\bgam(?:e|es|ing|er|ers)\b|ps5|xbox",
    ),
    Need(
        "light",
        r"light\b(?! (?:gr[ea]y|blue|green|pink|brown|gold))|lightweight|portable|خفيف",
        (Criterion("weight", "less", "g", weight=3),),
        r"light|portable|carry",
    ),
    Need(
        "laptop_charging",
        r"laptop|لابتوب|macbook|ماك بوك",
        (
            Criterion("power_output", "more", "W", weight=2),
            Criterion("charging", "more", "W", weight=2),
        ),
        r"laptop|macbook",
    ),
    Need(
        "study",
        r"study|student|school|college|universit|دراس|مذاكر|جامع[هي]|مدرس[هي]\b|كلي[هت]|طالب|طلاب",
        (
            Criterion("price", "less", supports=True),
            Criterion("battery_life", "more", "h", supports=True),
        ),
        r"\bstud(?:y|ents)\b(?! comfortable)",
        r"\bstud(?:y|ents)\b",
    ),
    Need(
        "work",
        r"office\b(?! noise)|business|for work\b|work laptop|شغل\b|عمل\b|مكتب\b|دوام|اجتماع",
        (Criterion("weight", "less", "g", supports=True),),
        r"professional|office|spreadsheet|business|meeting",
        r"\boffice\b|\bbusiness\b|hybrid workers|home-office",
    ),
    Need(
        "programming",
        r"programm|coding|developer|برمج|مبرمج",
        (Criterion("chip", says=_FAST_COMPUTER), Criterion("ram", "more", "GB")),
        r"\bdevelopers?\b|\bcode\b",
        r"\bdevelopers?\b|\bcoders?\b",
    ),
    Need(
        "editing",
        r"edit|photoshop|graphic design|designer|render|montage|مونتاج|رندر|جرافيك|مصمم"
        r"|للتصميم|والتصميم",
        (Criterion("graphics"), Criterion("chip", says=_FAST_COMPUTER)),
        r"designer|timeline|visual work|creator",
        r"(?:photo|video)(?:graphers|s)?,? (?:and (?:photo|video) )?edit|for creators|creative",
    ),
    Need(
        "engineering",
        r"engineer|autocad|solidworks|revit|cad\b|هندس[هي]|اوتوكاد|سوليدوركس",
        (
            Criterion("graphics", says=r"RTX|Radeon RX", weight=2),
            Criterion("ram", "more", "GB"),
        ),
        r"\bcad\b|engineer",
        r"\bcad\b|engineer",
    ),
    Need(
        "low_price",
        r"cheap\b|affordable|inexpensive|budget (?:phone|laptop|option)|^budget$|رخيص|اقتصادي",
        (Criterion("price", "less"),),
    ),
    Need(
        "easy_use",
        r"easy|simple|سهل|بسيط|كبار السن|كبيره? في السن",
        (),
        r"large text|first smartphone",
        r"\beasy to use|\bsimplest\b",
    ),
    Need(
        "top_model",
        r"(?:best|flagship|(?:most )?powerful|strongest|افضل|احسن|اقوي|فلاقشيب|فلاجشيب)\b"
        r"(?! (?:price|deal|value|seller|selling|سعر|عرض))",
        (Criterion("chip", says=f"{_FAST_PHONE}|{_FAST_COMPUTER}"),),
        told=r"^(?!.*\bwithout\b).*(?<!-)\bflagship\b(?!-| prices| cameras|\.)|\btop\b.*\bmodel\b",
        alone=True,
    ),
    Need(
        "drawing",
        r"draw|sketch|handwrit|رسم\b",  # not "رسوم" (fees) or "رسمي" (official)
        (Criterion("stylus", weight=2), Criterion("stylus", says=r"included")),
        r"draw|illustrat|sketch|handwrit",
        r"\bdraw|sketch",
    ),
    Need(
        "for_women",
        r"women|girl|sister|wife|mother|نساء|نسائي|بنات|بنت|زوجتي|امي\b|اختي|والده\b|والدتي",
        (),
        r"^for .*\bwomen",
    ),
    Need(
        "for_men",
        r"men\b|husband|brother|father|رجال|زوجي|اخوي|ابوي",
        (),
        r"^for (?:.*and )?men\b",
    ),
    _scent("oud", r"oud\b|عود\b", r"\boud|agarwood|عود"),
    _scent("woody", r"wood|خشب", r"wood|cedar|vetiver|خشب|صندل|أرز"),
    _scent("musky", r"musk|مسك", r"musk|مسك"),
    _scent("vanilla", r"vanilla|فانيل", r"vanilla|فاني"),
    _scent("rose", r"roses?\b|ورد\b|جوري", r"\broses?\b|ورد"),
    _scent("floral", r"floral|flower|زهور|زهري", r"flor|flower|\broses?\b|jasmin|ورد|ياسمين"),
    _scent(
        "fresh",
        r"fresh|citrus|منعش|حمضي|فريش",
        r"citr|bergamot|lemon|orange(?! (?:flower|blossom))|mandarin|برغموت|ليمون",
    ),
    _scent("amber", r"amber|عنبر", r"amber|عنبر"),
    _scent("sandalwood", r"sandal|صندل", r"sandal|صندل"),
    _scent("leather", r"leather|جلد|جلود", r"leather|جلد|جلود"),
    _scent("caramel", r"caramel|toffee|praline|كراميل", r"caramel|toffee|praline|كراميل"),
    _scent("jasmine", r"jasmin|ياسمين", r"jasmin|ياسمين"),
    _scent("saffron", r"saffron|زعفران", r"saffron|زعفران"),
    _scent("fruity", r"fruit|فواكه|فاكهي", r"fruit|berry|peach|apple|فواكه"),
)  # fmt: skip


@dataclass(frozen=True)
class Fit:
    product: Product
    score: float
    reasons: tuple[str, ...] = ()  # published values that speak for the need
    unknown: tuple[str, ...] = ()  # what nobody states for this product
    met: int = 0  # how many of the needs have evidence


@dataclass(frozen=True)
class NeedRanking:
    needs: tuple[str, ...]
    fits: list[Fit] = field(default_factory=list)  # best first; only products with evidence
    considered: int = 0


# "ما", "مو", "not" refuse what follows a few words later; "بدون", "no" only what is next to them.
_NOT = {"ما", "مو", "مب", "ماني", "مابي", "مابغي", "not", "dont", "don", "doesnt", "never"}
_WITHOUT = {"بدون", "غير", "بلا", "without", "no"}
_WANTS = {"ابي", "ابغي", "ابغا", "بس", "لكن", "مع", "want", "need", "but", "with", "just"}
_ASKS = {"هو", "هي", "افضل", "احسن", "الفرق", "رايك"}  # "ما افضل": what is the best
_REACH = 5


# A word's start: Arabic writes "and", "for" and "the" onto the word itself.
_START = r"(?:^|(?<=\s))(?:و|لل|ل|ب|بال|ال|وال)?"


def _said(text: str) -> tuple[set[str], set[str]]:
    """The names of the needs the text asks for, and of those it refuses."""
    words = normalize(re.sub(r"['\u2019]", "", text)).split()
    joined = " ".join(words)
    wanted, refused = set[str](), set[str]()
    for need in NEEDS:
        for m in re.finditer(rf"{_START}(?:{need.words})", joined):
            at = joined.count(" ", 0, m.start())
            (refused if _refused(words, at) else wanted).add(need.name)
    return wanted, refused - wanted


def _refused(words: list[str], at: int) -> bool:
    """Whether the word at `at` is something the visitor does not want or care about. In doubt
    it is: a need left out costs an order, one ranked for against their word costs trust."""
    for i in range(at - 1, max(-1, at - 1 - _REACH), -1):
        word, before = words[i], words[i - 1] if i else ""
        if word in _NOT:
            return not (word == "ما" and words[i + 1] in _ASKS)
        if word in _WITHOUT and at - i <= 2:
            return True
        if word in _WANTS and before not in _NOT:
            return False
    return False


def needs_in(text: str) -> tuple[Need, ...]:
    wanted, _ = _said(text)
    found = tuple(n for n in NEEDS if n.name in wanted)
    return tuple(n for n in found if not n.alone or len(found) == 1)


def refused_in(text: str) -> frozenset[str]:
    """Needs the text turns down ("a perfume that is not rose"): never ranked for."""
    return frozenset(_said(text)[1])


def without(
    names: Iterable[str], products: Sequence[Product], catalog: CatalogService
) -> tuple[list[Product], int]:
    """The products whose published notes hold none of the refused scents, and how many of them
    publish no notes at all: for those it is unknown, not a no."""
    refused = [n.name for n in NEEDS if n.name in set(names) and _is_scent(n)]
    if not refused:
        return list(products), 0
    needs = [n for n in NEEDS if n.name in refused]
    kept, silent = list[Product](), list[Product]()
    for p in products:
        named = normalize(f"{p.name.en} {p.name.ar} {p.description.ar} {p.description.en}")
        if any(_names(n, named) for n in needs) or rank(needs, [p], catalog).fits:
            continue
        (kept if catalog.facts.get(p.id, "notes") else silent).append(p)
    # A refused scent is said of a perfume: mists and sets of the listing follow.
    kept.sort(key=lambda p: not _judge(_PERFUME, p, catalog, {})[0])
    return kept + silent, len(silent)


def with_scents(
    text: str, products: Iterable[Product], catalog: CatalogService
) -> tuple[list[str], list[Product]]:
    """The scents a text asks for, and the products whose name or published notes have them all.
    None when it also asks for a use: there the best fit counts, not only having it."""
    said = [n for n in needs_in(text) if n.name not in ("low_price", "for_women", "for_men")]
    if not said or not all(_is_scent(n) for n in said):
        return [], []

    def has(need: Need, p: Product) -> bool:
        return _names(need, normalize(f"{p.name.en} {p.name.ar}")) or bool(
            rank([need], [p], catalog).fits
        )

    return [n.name for n in said], [p for p in products if all(has(n, p) for n in said)]


_MEN = re.compile(r"\bmen\b|\bmens\b|رجال")
_WOMEN = re.compile(r"\bwomen\b|\bwomens\b|\blad(?:y|ies)\b|نسائ|نساء")


def for_someone_else(text: str, products: Iterable[Product], catalog: CatalogService) -> set[str]:
    """The products whose name, page or section gives them to men when the text asks for a woman,
    or the other way round: a gift set for a mother is not a men's care set."""
    asked = {n.name for n in needs_in(text)} & {"for_women", "for_men"}
    if len(asked) != 1:
        return set()
    wanted, other = (_WOMEN, _MEN) if asked == {"for_women"} else (_MEN, _WOMEN)
    out = set[str]()
    for p in products:
        page = catalog.facts.suits(p.id)
        filed = " ".join((p.category, *p.categories))  # "women-perfumes"
        said = f"{p.name.en} {p.name.ar} {page.en if page else ''} {filed}"
        said = normalize(re.sub(r"['\u2019]", "", said))
        if other.search(said) and not wanted.search(said):
            out.add(p.id)
    return out


def _is_scent(need: Need) -> bool:
    return any(c.field == "notes" for c in need.criteria)


def _names(need: Need, normalized: str) -> bool:
    return re.search(rf"{_START}(?:{need.words})", normalized) is not None


def rank(
    needs: Sequence[Need], products: Sequence[Product], catalog: CatalogService
) -> NeedRanking:
    """The products with published evidence for the needs, best first; the shop's own order
    (as given) decides between equals."""
    rules = [(n, c) for n in needs for c in n.criteria]
    spread = {
        c: sorted(v for p in products if (v := _number(c, p, catalog)) is not None)
        for _, c in rules
        if c.prefer != "stated"
    }
    fits = []
    for product in products:
        score, met, reasons, unknown = 0.0, 0, dict[str, None](), dict[str, None]()
        page, support = None, 0.0
        for need in needs:
            before = score
            for rule in need.criteria:
                value, reason = _judge(rule, product, catalog, spread)
                if rule.supports:
                    support += rule.weight * value
                else:
                    score += rule.weight * value
                if value and reason and rule.field != "product_type":
                    reasons[reason] = None
            suits = catalog.facts.suits(product.id)
            if need.suits and suits and re.search(need.suits, suits.en, re.I):
                score += 1.5
                page = f"the shop's page: {_for(suits.en)}"
            elif need.told and (told := _told(need.told, product)):
                score += 1.5
                page = f"the shop's description: {told}"
            if score > before:
                met += 1
                if need.alone:  # which of the top models leads is the shop's own order
                    score = before + 1
            else:
                unknown |= dict.fromkeys(
                    c.field
                    for c in need.criteria
                    if c.field != "price" and catalog.facts.state(product.id, c.field) == "unknown"
                )
        if score > 0:
            why = (*list(reasons)[:2], page) if page else tuple(reasons)[:3]
            fits.append(Fit(product, round(score + support, 3), why, tuple(unknown), met))
    # "Sandalwood and amber": one with both comes before one that is all amber.
    fits.sort(key=lambda f: (-f.met, -f.score))
    return NeedRanking(tuple(n.name for n in needs), fits, len(products))


def _for(suits: str) -> str:
    said = suits.rstrip(".")
    return said if said.lower().startswith("for ") else f"for {said}"


def _told(speaks: str, product: Product) -> str | None:
    """The sentence of the shop's description that speaks for a need, unless it denies it."""
    text = " ".join([product.short.en, product.description.en])
    for sentence in re.split(r"(?<=[.;!?])\s+", text):
        if re.search(speaks, sentence, re.I) and not re.search(r"\b(?:not|no|never)\b", sentence):
            return sentence.strip()[:_MAX_TOLD]
    return None


def _judge(
    rule: Criterion, product: Product, catalog: CatalogService, spread: dict[Criterion, list[float]]
) -> tuple[float, str | None]:
    """How far the stated facts speak for the rule, 0 to 1, and the published value that does."""
    if rule.prefer == "stated":
        for fact in catalog.facts.get(product.id, rule.field):
            said = fact.text.en
            if re.match(r"(?:no|none|not)\b", said, re.I):
                continue
            if rule.says is None or re.search(rule.says, said, re.I):
                return 1.0, f"{fact.label.en}: {said}"
        return 0.0, None
    number = _number(rule, product, catalog)
    if number is None:
        return 0.0, None
    values = spread[rule]
    below = sum(v < number for v in values) + sum(v == number for v in values) / 2
    share = below / len(values)
    if rule.field == "price":  # in the result already, and dear is no evidence of cheap
        return max(0.0, 1 - 2 * share), None
    fact = catalog.facts.get(product.id, rule.field)[0]
    good = share if rule.prefer == "more" else 1 - share
    # Below the middle of the listing the value is no reason to pick it.
    return good, f"{fact.label.en}: {fact.text.en}" if good >= 0.5 else None


def _number(rule: Criterion, product: Product, catalog: CatalogService) -> float | None:
    if rule.field == "price":
        return product.price
    facts = catalog.facts.get(product.id, rule.field)
    return facts[0].number if facts and facts[0].unit == rule.unit else None
