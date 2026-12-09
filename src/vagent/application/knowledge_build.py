"""Builds a site's KnowledgeBook from reviewed files.

Each reader turns one file format into draft documents; `build_book` then applies the same
rules to all of them:
- a product the shop does not list never gets a document (reported, not guessed);
- no amount of money survives: a sentence or table row stating one is left out;
- where a comparison table disagrees with the product page on a number, the product page wins
  and the row is left out (reported);
- a document keeps its version while its content is the same, and gets the next one when it
  changes; one whose source is gone is dropped.
"""

import csv
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vagent.application.services.comparison import criterion_key
from vagent.domain.catalog import Localized
from vagent.domain.knowledge import (
    Evidence,
    KnowledgeBook,
    KnowledgeDoc,
    KnowledgeKind,
    KnowledgeSource,
    Passage,
    compares_price,
    states_price,
)

MAX_PASSAGE_CHARS = 1600  # about 400 tokens of English
_SENTENCE = re.compile(r"(?<=[.!?؟])\s+")
_NUMBER = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(cm|kg|TB)?", re.IGNORECASE)
_SCALE = {"cm": 10, "kg": 1000, "tb": 1024}  # to mm, g and GB, as other pages write them
_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass
class DraftPassage:
    text: Localized
    evidence: Evidence
    heading: Localized | None = None
    product_ids: list[str] | None = None  # None: the document's
    sources: list[KnowledgeSource] = field(default_factory=list)


@dataclass
class Draft:
    doc_id: str
    kind: KnowledgeKind
    title: Localized
    passages: list[DraftPassage]
    source_file: str
    product_ids: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    public: bool = False
    source_date: str | None = None
    limitations: str | None = None
    repeated: int = 0  # paragraphs left out because an earlier article holds them


@dataclass
class Report:
    """What a build did, for the manifest: nothing is left out silently."""

    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: int = 0
    removed: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # doc_id -> reason
    prices_removed: dict[str, int] = field(default_factory=dict)  # doc_id -> sentences and rows
    conflicts: list[dict[str, str]] = field(default_factory=list)
    repeated: int = 0  # paragraphs several articles share, kept once


class Specs:
    """The numbers each product page states, to check comparison tables against."""

    def __init__(self, folder: Path | None) -> None:
        self._folder = folder
        self._seen: dict[str, dict[str, str]] = {}

    def of(self, sku: str) -> dict[str, str]:
        if sku not in self._seen:
            path = self._folder / f"{sku}.json" if self._folder else None
            rows = _load(path).get("specs") or [] if path and path.exists() else []
            self._seen[sku] = {criterion_key(r[0]): r[2] for r in rows if len(r) >= 3}
        return self._seen[sku]


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _lines(path: Path) -> list[Any]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _loc(value: Any) -> Localized:
    """`[en, ar]` or `{"en", "ar"}`."""
    if isinstance(value, dict):
        return Localized(en=value["en"], ar=value["ar"])
    return Localized(en=value[0], ar=value[1])


def _join(parts: Iterable[Localized], sep: str = "\n") -> Localized:
    parts = list(parts)
    return Localized(en=sep.join(p.en for p in parts), ar=sep.join(p.ar for p in parts))


def _source(title: str, url: Any, date: str | None = None) -> list[KnowledgeSource]:
    if not (isinstance(url, str) and url.startswith(("http://", "https://"))):
        return []
    return [KnowledgeSource(title=title[:300], url=url, date=date or None)]


# ---- readers ---------------------------------------------------------------------------


def read_articles(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """A folder of storefront comparison articles and guides, one JSON file each. A paragraph
    several of them share is kept in the first only: copies would crowd out other answers.
    `videos`: a file of video summaries. An article's section quoting one is left out, because
    the summary's own document says it is a reviewer's opinion and the article would not."""
    summaries = _load(path.parent / options["videos"]) if "videos" in options else []
    quoted = {_loc(v["summary"]).en for v in summaries}
    seen: set[str] = set()
    for file in sorted(path.glob(options.get("glob", "*.json"))):
        if file.name == "index.json":
            continue
        a = _load(file)
        skus = a["skus"]
        sources = [s for x in a.get("sources") or [] for s in _source(x["title"], x["url"])]
        passages = [DraftPassage(_loc(a["verdict"]), "shop_advice", _loc(["Verdict", "الخلاصة"]))]
        for pick in a.get("pick") or []:
            reasons = _join(map(_loc, pick["if"]), "; ")
            passages.append(
                DraftPassage(
                    Localized(
                        en=f"Choose {{{pick['sku']}}} if: {reasons.en}",
                        ar=f"اختر {{{pick['sku']}}} إذا: {reasons.ar}",
                    ),
                    "shop_advice",
                    _loc(["Who should pick it", "لمن يناسب"]),
                    [pick["sku"]],
                )
            )
        n = len(skus)
        rows = [
            Localized(
                en=f"{r[0]}: " + "; ".join(f"{{{s}}} = {v}" for s, v in zip(skus, r[2 : 2 + n],
                                                                          strict=True)),
                ar=f"{r[1]}: " + "؛ ".join(f"{{{s}}} = {v}" for s, v in zip(skus, r[2 + n :],
                                                                          strict=True)),
            )
            for r in a.get("specs") or []
        ]  # fmt: skip
        if rows:
            passages.append(
                DraftPassage(
                    _join(rows), "manufacturer_spec", _loc(["Side by side", "مقارنة المواصفات"])
                )
            )
        repeated = 0
        for section in a.get("sections") or []:
            heading = _loc(section["h"]) if section.get("h") else None
            paragraphs = list(map(_loc, section["p"]))
            if any(p.en in quoted for p in paragraphs):
                repeated += len(paragraphs)
                continue
            fresh = [p for p in paragraphs if p.en not in seen]
            repeated += len(paragraphs) - len(fresh)
            seen.update(p.en for p in fresh)
            for chunk in _chunks(fresh):
                passages.append(DraftPassage(chunk, "shop_advice", heading, None, sources))
        yield Draft(
            doc_id=f"article:{a['slug']}",
            kind="guide" if a.get("kind") == "guide" else "comparison",
            title=_loc(a["title"]),
            keywords=[_loc(a["dek"]).en, _loc(a["dek"]).ar],
            product_ids=skus,
            passages=[
                p if p.sources else DraftPassage(p.text, p.evidence, p.heading, p.product_ids,
                                                 sources)
                for p in passages
            ],
            source_file=file.name,
            source_date=a.get("updated"),
            public=bool(options.get("public", False)),
            repeated=repeated,
        )  # fmt: skip


def read_questions(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """Researched customer questions (JSON lines): pairs, their follow-ups and guides."""
    for r in _lines(path):
        types = {e["type"] for e in r["evidence"]}
        # The weakest basis names the answer: advice that leans on an opinion is an opinion.
        basis: Evidence = "shop_advice"
        if "reviewer_opinion" in types:
            basis = "reviewer_opinion"
        elif "independent_test" in types:
            basis = "independent_test"
        elif types <= {"general_expertise", "regulation"}:
            basis = "general_expertise"
        sources = [
            s for e in r["evidence"] for s in _source(e["title"], e.get("url"), e.get("date"))
        ]
        passages = [DraftPassage(_asked(_loc(r["answer"])), basis, None, None, sources)]
        if r.get("ask_first"):
            passages.append(
                DraftPassage(
                    _loc(r["ask_first"]),
                    "shop_advice",
                    Localized(en="Ask the visitor", ar="سؤال للزبون"),
                )
            )
        ids = r["product_ids"]
        rows = [
            Localized(
                en=f"{c['label']['en']}: "
                + "; ".join(f"{{{s}}} = {v}" for s, v in zip(ids, c["values_en"], strict=True)),
                ar=f"{c['label']['ar']}: "
                + "؛ ".join(f"{{{s}}} = {v}" for s, v in zip(ids, c["values_ar"], strict=True)),
            )
            for c in r.get("criteria") or []
        ]
        if rows:
            passages.append(
                DraftPassage(
                    _join(rows), basis, _loc(["Side by side", "مقارنة"]), None, sources
                )
            )  # fmt: skip
        yield Draft(
            doc_id=f"question:{r['id']}",
            kind="guide" if r["kind"] == "guide" else "comparison",
            title=_loc(r["question"]),
            keywords=[*r.get("variants_ar", []), *r.get("tags", []), r["intent"]],
            product_ids=ids,
            passages=passages,
            source_file=path.name,
            source_date=max((e["date"] for e in r["evidence"] if e.get("date")), default=None),
            limitations=_text(r.get("limitations")),
        )


_ASK = re.compile(r"^(?:Ask\b[^.]*\.|اسأل[^.]*\.)\s*")


def _asked(text: Localized) -> Localized:
    """An answer that opens by telling the assistant what to ask says so, or it is read out to
    the visitor as advice."""

    def mark(value: str, label: str) -> str:
        found = _ASK.match(value)
        return f"[{label}: {found[0].strip()}] {value[found.end() :]}".strip() if found else value

    return Localized(en=mark(text.en, "Ask the visitor"), ar=mark(text.ar, "سؤال للزبون"))


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("en")
    if isinstance(value, list):
        value = " ".join(map(str, value))
    return str(value) if value else None


def read_review_pairs(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """Review research on product pairs (`reviews.json`, the comparison tool's own file)."""
    only = {tuple(p) for p in options.get("only", [])}
    for p in _load(path)["pairs"]:
        ids = p["skus"]
        if only and tuple(ids) not in only:
            continue
        sources = [s for x in p["sources"] for s in _source(x["title"], x["url"], p["researched"])]
        passages = [
            DraftPassage(
                Localized(
                    en=f"{{{a['sku']}}}: {a['when']['en']} {a['tradeoff']['en']}",
                    ar=f"{{{a['sku']}}}: {a['when']['ar']} {a['tradeoff']['ar']}",
                ),
                "shop_advice", _loc(["Who should pick it", "لمن يناسب"]), [a["sku"]], sources,
            )
            for a in p.get("advice", [])
        ]  # fmt: skip
        if p.get("criteria"):
            rows = [
                Localized(
                    en=f"{c['label']['en']}: "
                    + "; ".join(f"{{{s}}} = {v['en']}" for s, v in zip(ids, c["values"],
                                                                      strict=True)),
                    ar=f"{c['label']['ar']}: "
                    + "؛ ".join(f"{{{s}}} = {v['ar']}" for s, v in zip(ids, c["values"],
                                                                      strict=True)),
                )
                for c in p["criteria"]
            ]  # fmt: skip
            passages.append(
                DraftPassage(
                    _join(rows), "reviewer_opinion", _loc(["Findings", "نتائج المراجعات"]),
                    None, sources,
                )
            )  # fmt: skip
        for qa in p.get("faq", []):
            passages.append(
                DraftPassage(_loc(qa["a"]), "shop_advice", _loc(qa["q"]), None, sources)
            )
        yield Draft(
            doc_id="review:" + "-".join(ids),
            kind="review",
            title=Localized(en=f"{{{ids[0]}}} or {{{ids[1]}}}", ar=f"{{{ids[0]}}} أو {{{ids[1]}}}"),
            product_ids=ids,
            passages=passages,
            source_file=path.name,
            source_date=p["researched"],
            limitations=p.get("avoid"),
        )


_R_EVIDENCE: dict[str, Evidence] = {
    "manufacturer": "manufacturer_spec",
    "independent_test": "independent_test",
    "reviewer_opinion": "reviewer_opinion",
    "editorial": "shop_advice",
}


def read_product_research(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """Research rows per product (JSON lines) with a CSV of their numbered sources."""
    with (path.parent / options["sources"]).open(encoding="utf-8-sig", newline="") as f:
        sources = {r["source_id"]: r for r in csv.DictReader(f)}
    by_sku: dict[str, list[Any]] = {}
    for r in _lines(path):
        by_sku.setdefault(r["sku"], []).append(r)
    for sku, rows in by_sku.items():
        passages = []
        for r in rows:
            if r["type"] == "video_review":  # a link with no summary answers nothing
                continue
            cited = [
                s for i in r["source_ids"] if (x := sources.get(i))
                for s in _source(f"{x['publisher']}: {x['title']}", x["url"], x["published"])
            ]  # fmt: skip
            passages.append(
                DraftPassage(
                    _loc(r), _R_EVIDENCE[r["evidence"]],
                    Localized(en=r["label_en"], ar=r["label_ar"]), None, cited,
                )
            )  # fmt: skip
        yield Draft(
            doc_id=f"research:{sku}",
            kind="review",
            title=Localized(en=f"{{{sku}}}: research", ar=f"{{{sku}}}: بحث"),
            product_ids=[sku],
            passages=passages,
            source_file=path.name,
        )


def read_product_notes(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """Who each product suits and its honest limits, from the storefront's product files."""
    for file in sorted(path.glob("*.json")):
        p = _load(file)
        parts = []
        if p.get("for"):
            suits = _loc(p["for"])
            parts.append(Localized(en=f"Suits: {suits.en}", ar=f"يناسب: {suits.ar}"))
        if p.get("limits"):
            limits = _join(map(_loc, p["limits"]), "; ")
            parts.append(Localized(en=f"Limits: {limits.en}", ar=f"حدوده: {limits.ar}"))
        if len(parts) < options.get("min_parts", 1):
            continue
        source = _source("Product page source", p.get("spec_source") or p.get("source_url"))
        yield Draft(
            doc_id=f"note:{p['sku']}",
            kind="product_note",
            title=Localized(en=f"{{{p['sku']}}}", ar=f"{{{p['sku']}}}"),
            product_ids=[p["sku"]],
            passages=[DraftPassage(_join(parts), "shop_advice", None, None, source)],
            source_file=file.name,
            public=True,
        )


def read_videos(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """Summaries of what reviewers' videos cover; `products`: comparison id -> product ids."""
    products = {
        c["id"]: c["products"] for c in _load(path.parent / options["comparisons"])
    }  # fmt: skip
    for v in _load(path):
        yield Draft(
            doc_id="video:" + _SLUG.sub("-", v["pack_id"]).strip("-"),
            kind="review",
            title=Localized(en=v["title"], ar=v["title"]),
            product_ids=products[v["pack_id"]],
            passages=[
                DraftPassage(
                    _loc(v["summary"]), "reviewer_opinion", None, None,
                    _source(f"{v['channel']} (video): {v['title']}", v["url"], v["date"]),
                )
            ],
            source_file=path.name,
            source_date=v["date"],
            limitations="Summary of the video's published description and chapters, not a viewing.",
        )  # fmt: skip


def read_expertise(path: Path, options: Mapping[str, Any]) -> Iterator[Draft]:
    """General expertise questions about a kind of product (a fragrance guide)."""
    for r in _load(path)["records"]:
        shop = r["evidence_type"] == "demo_store_data"
        sources = [
            s for x in r["sources"] for s in _source(x["ref"], x["ref"], x.get("accessed"))
        ]  # fmt: skip
        yield Draft(
            doc_id=f"expertise:{r['id']}",
            kind="guide",
            title=_loc(r["question"]),
            keywords=[*r["retrieval_tags"], r["intent"]],
            passages=[
                DraftPassage(
                    _loc(r["answer"]), "shop_advice" if shop else "general_expertise",
                    None, None, sources,
                )
            ],
            source_file=path.name,
            source_date=max((x["accessed"] for x in r["sources"] if "accessed" in x), default=None),
            limitations=_text(r.get("limitations")),
        )  # fmt: skip


READERS: dict[str, Callable[[Path, Mapping[str, Any]], Iterator[Draft]]] = {
    "articles": read_articles,
    "questions": read_questions,
    "review_pairs": read_review_pairs,
    "product_research": read_product_research,
    "product_notes": read_product_notes,
    "videos": read_videos,
    "expertise": read_expertise,
}


# ---- rules -----------------------------------------------------------------------------


def _chunks(paragraphs: Iterable[Localized]) -> Iterator[Localized]:
    """Neighbouring paragraphs joined up to one passage's length; a paragraph is never cut."""
    held: list[Localized] = []
    for p in paragraphs:
        if held and sum(len(h.en) for h in held) + len(p.en) > MAX_PASSAGE_CHARS:
            yield _join(held)
            held = []
        held.append(p)
    if held:
        yield _join(held)


def _without_prices(text: Localized) -> tuple[Localized, int]:
    """The text without the sentences (or table rows) that state an amount of money."""
    removed = 0

    def clean(value: str) -> str:
        nonlocal removed
        lines = []
        for line in value.split("\n"):
            parts = _SENTENCE.split(line)
            kept = [s for s in parts if not states_price(s)]
            removed += len(parts) - len(kept)
            if kept:
                lines.append(" ".join(kept))
        return "\n".join(lines).strip()

    return Localized(en=clean(text.en), ar=clean(text.ar)), removed


def _named(text: Localized, names: Mapping[str, Localized]) -> Localized:
    """`{SKU}` placeholders become the product's name."""

    def fill(value: str, lang: str) -> str:
        return re.sub(
            r"\{([^{}\s]+)\}",
            lambda m: names[m[1]].get(lang) if m[1] in names else m[0],
            value,
        )

    return Localized(en=fill(text.en, "en"), ar=fill(text.ar, "ar"))


def _numbers(text: str) -> set[float]:
    return {
        round(float(n.replace(",", "")) * _SCALE.get(unit.lower(), 1), 3)
        for n, unit in _NUMBER.findall(text)
    }


def _disagreement(row: str, specs: Specs) -> tuple[str, str, str] | None:
    """(product, page value, row value) when a table row and the page give other numbers."""
    label, _, values = row.partition(": ")
    key = criterion_key(label)
    for sku, value in re.findall(r"\{([^{}\s]+)\} = ([^;]*)", values):
        page = specs.of(sku).get(key)
        if page is None:
            continue
        ours, theirs = _numbers(value), _numbers(page)
        if ours and theirs and not ours & theirs:
            return sku, page, value
    return None


def _checked(
    draft: Draft, names: Mapping[str, Localized], specs: Specs, report: Report
) -> list[Passage]:
    passages: list[Passage] = []
    for p in draft.passages:
        text = p.text
        if " = " in text.en:  # a table: drop the rows the product page contradicts
            en, ar = text.en.split("\n"), text.ar.split("\n")
            keep = []
            for i, row in enumerate(en):
                if (found := _disagreement(row, specs)) is None:
                    keep.append(i)
                    continue
                sku, page, ours = found
                report.conflicts.append(
                    {"doc_id": draft.doc_id, "product_id": sku, "row": row.partition(":")[0],
                     "product_page": page, "document": ours}
                )  # fmt: skip
            text = Localized(en="\n".join(en[i] for i in keep), ar="\n".join(ar[i] for i in keep))
        text, removed = _without_prices(text)
        if removed:
            report.prices_removed[draft.doc_id] = (
                report.prices_removed.get(draft.doc_id, 0) + removed
            )
        if not text.en or not text.ar:
            continue
        ids = draft.product_ids if p.product_ids is None else p.product_ids
        passages.append(
            Passage(
                id=f"{draft.doc_id}#{len(passages) + 1}",
                heading=_named(p.heading, names) if p.heading else None,
                text=_named(text, names),
                evidence=p.evidence,
                product_ids=ids,
                sources=p.sources,
                relative_price=compares_price(text.en) or compares_price(text.ar),
            )
        )
    return passages


def _title(draft: Draft, names: Mapping[str, Localized]) -> Localized:
    """The title, or the product names when it states an amount of money."""
    title = _named(draft.title, names)
    if not (states_price(title.en) or states_price(title.ar)):
        return title
    product_names = [names[i] for i in draft.product_ids]
    return _join(product_names, " / ")


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def build_book(
    tenant_id: str,
    drafts: Iterable[Draft],
    names: Mapping[str, Localized],
    *,
    built_at: str,
    specs: Specs | None = None,
    previous: KnowledgeBook | None = None,
) -> tuple[KnowledgeBook, Report]:
    """`names`: every product the shop lists. `previous`: the book this one replaces."""
    if previous is not None and previous.tenant_id != tenant_id:
        raise ValueError(f"the previous book belongs to {previous.tenant_id}, not {tenant_id}")
    specs = specs or Specs(None)
    before = {d.doc_id: d for d in previous.docs} if previous else {}
    report, docs = Report(), dict[str, KnowledgeDoc]()
    for draft in drafts:
        report.repeated += draft.repeated
        if unknown := [i for i in draft.product_ids if i not in names]:
            report.skipped[draft.doc_id] = "not in the catalog: " + ", ".join(unknown)
            continue
        if draft.doc_id in docs:
            raise ValueError(f"two documents named {draft.doc_id}")
        passages = _checked(draft, names, specs, report)
        if not passages:
            report.skipped[draft.doc_id] = "nothing left after the price and conflict rules"
            continue
        doc = KnowledgeDoc(
            tenant_id=tenant_id,
            doc_id=draft.doc_id,
            kind=draft.kind,
            title=_title(draft, names),
            keywords=[k for k in draft.keywords if not states_price(k)],
            product_ids=draft.product_ids,
            public=draft.public,
            source_file=draft.source_file,
            source_date=draft.source_date,
            limitations=draft.limitations,
            passages=passages,
            content_hash="",
        )
        digest = _digest(doc.model_dump(exclude={"version", "content_hash"}))
        old = before.get(draft.doc_id)
        if old is None:
            version = 1
            report.added.append(draft.doc_id)
        elif old.content_hash == digest:
            version = old.version
            report.unchanged += 1
        else:
            version = old.version + 1
            report.changed.append(draft.doc_id)
        docs[draft.doc_id] = doc.model_copy(update={"content_hash": digest, "version": version})
    report.removed = sorted(before.keys() - docs.keys())
    ordered = [docs[i] for i in sorted(docs)]
    book = KnowledgeBook(
        tenant_id=tenant_id,
        revision=_digest([[d.doc_id, d.content_hash] for d in ordered])[:12],
        built_at=built_at,
        docs=ordered,
    )
    return book, report
