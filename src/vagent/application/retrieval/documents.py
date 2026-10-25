"""Retrieval units and their searchable text.

Products and policies are different units. A product (variants inside it) is one unit: its
text is short, so it is never chunked. A policy is split along its own structure: one unit
per section and one per FAQ entry, each keeping the policy id, title, heading, language and
effective date.

How a product becomes searchable text is a versioned template, itself a retrieval knob:
more fields can help vague queries or pollute exact ones, and only the dev set says which.
No template includes price, stock or price-band tags: those are live facts, read from the
catalog when a tool answers, never from an index.
"""

import re
from dataclasses import dataclass
from typing import Literal

from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import PolicyBook, Product

UnitKind = Literal["product", "policy_section", "faq"]
ProductTemplate = Literal["names_v1", "short_v1", "full_v1"]
PRODUCT_TEMPLATES: tuple[ProductTemplate, ...] = ("names_v1", "short_v1", "full_v1")


@dataclass(frozen=True)
class SearchDoc:
    """One retrieval unit: its id, the text indexed for it, and what to cite."""

    id: str  # product id, "policy:<id>#<heading-slug>" or "faq:<id>"
    kind: UnitKind
    text: str  # what lexical and dense retrieval see (both languages)
    title: str  # short English label for traces and evidence
    source: str  # provenance: where the unit's facts come from
    source_url: str | None
    version: str  # catalog version or policy effective date


def product_text(product: Product, catalog: CatalogService, template: ProductTemplate) -> str:
    """The product's searchable text for one template version."""
    p = product
    brand = next((b for b in catalog.catalog.brands if b.slug == p.brand), None)
    category = next((c for c in catalog.catalog.categories if c.slug == p.category), None)
    parent = next(
        (c for c in catalog.catalog.categories if category and c.slug == category.parent), None
    )
    parts = [p.name.en, p.name.ar, *(brand.aliases if brand else []), *p.aliases]
    if brand and brand.name.lower() not in p.name.en.lower():
        parts.append(brand.name)
    for c in (category, parent):
        if c:
            parts += [c.name.en, c.name.ar]
    for slug in p.colors:
        parts += [catalog.color_name(slug, "en"), catalog.color_name(slug, "ar")]
    if template in ("short_v1", "full_v1"):
        parts += [p.short.en, p.short.ar, *p.key_specs, *p.compat]
    if template == "full_v1":
        parts += [p.description.en, p.description.ar, *p.features, *p.specs.values()]
    return "\n".join(part for part in parts if part)


def product_docs(catalog: CatalogService, template: ProductTemplate) -> list[SearchDoc]:
    return [
        SearchDoc(
            id=p.id,
            kind="product",
            text=product_text(p, catalog, template),
            title=p.name.en,
            source=p.provenance.source,
            source_url=p.provenance.source_url,
            version=catalog.catalog.version,
        )
        for p in catalog.catalog.products
    ]


def policy_doc_id(policy_id: str, heading_en: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", heading_en.lower()).strip("-")
    return f"policy:{policy_id}#{slug}"


def policy_docs(book: PolicyBook) -> list[SearchDoc]:
    """One unit per policy section and per FAQ entry, both languages in each."""
    docs = []
    for policy in book.policies:
        for section in policy.sections:
            docs.append(
                SearchDoc(
                    id=policy_doc_id(policy.id, section.h.en),
                    kind="policy_section",
                    text="\n".join(
                        (
                            f"{policy.title.en} > {section.h.en}",
                            section.p.en,
                            f"{policy.title.ar} > {section.h.ar}",
                            section.p.ar,
                        )
                    ),
                    title=f"{policy.title.en} > {section.h.en}",
                    source=book.source,
                    source_url=None,
                    version=book.effective,
                )
            )
    for entry in book.faq:
        docs.append(
            SearchDoc(
                id=f"faq:{entry.id}",
                kind="faq",
                text="\n".join((entry.q.en, entry.a.en, entry.q.ar, entry.a.ar)),
                title=entry.q.en,
                source=book.source,
                source_url=None,
                version=book.effective,
            )
        )
    return docs
