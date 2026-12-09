"""What the model knows about one store before any tool runs.

- `abilities`: what the assistant can and cannot do, derived from the tools offered on this
  turn. Written by hand in a site's profile, these lines drifted from the tools and told the
  model it could not place the order its own checkout tools place.
- `department_index`: the store's main sections with their product counts, from the catalog.
- `StoreGuide`: the store's own words, from its data folder: a short business profile
  (profile.md, always in context), its catalog map (catalog_map.toml) and guides (skills/, each
  read only when relevant).
"""

import re
import tomllib
from collections import Counter
from collections.abc import Collection, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from vagent.application.context import estimate_tokens
from vagent.application.retrieval.text import normalize
from vagent.application.services.catalog import CatalogService
from vagent.application.services.catalog_map import Kind, catalog_map, load_kinds

MAX_PROFILE_TOKENS = 500
MAX_GUIDE_TOKENS = 500
# Sections listed by name; a store with more says how many are left out.
MAX_DEPARTMENTS = 16
# The sections index is permanent context: its share of the budget is fixed.
MAX_INDEX_TOKENS = 900

# (tools that give the ability: any one is enough, what the assistant can do with them,
#  what to say it cannot do without them). Both names of a tool that is being renamed are
# listed, so the profile stays true on either tool surface.
_ABILITIES: tuple[tuple[frozenset[str], str, str | None], ...] = (
    (
        frozenset({"search_products", "discover_products"}),
        "search the store's catalog and recommend products with current prices and stock",
        "see the catalog, prices or stock",
    ),
    (
        frozenset({"compare_products"}),
        "compare products side by side",
        None,
    ),
    (
        frozenset({"open_page", "open_quick_view", "presentation_action"}),
        "open products, sections and the cart on the visitor's screen when they ask",
        None,
    ),
    (
        frozenset({"get_policy", "get_knowledge"}),
        "answer from the store's own policies",
        None,
    ),
    (
        frozenset({"confirm_add_to_cart", "update_cart"}),
        "offer a product for the cart and add it once the visitor says yes",
        "add to the cart",
    ),
    (
        frozenset({"edit_cart", "update_cart"}),
        "read the cart and change its lines when the visitor asks",
        None,
    ),
    (
        frozenset({"confirm_order"}),
        "review the order with the visitor and place it after their explicit confirmation",
        "place orders: the visitor finishes on the store's checkout page",
    ),
    (
        frozenset({"lookup_order", "order_support"}),
        "check one of the visitor's own orders with its number, order key and billing email",
        "see orders or accounts",
    ),
    (
        frozenset({"request_return"}),
        "prepare a return request that the visitor confirms",
        "cancel, return or refund an order: explain the policy and point to customer support",
    ),
)
_NEVER = "take payment or card details; approve discounts or price changes"


def abilities(offered: Collection[str]) -> tuple[list[str], list[str]]:
    """(can, cannot) for the tools offered on this turn."""
    names = frozenset(offered)
    can = [does for tools, does, _ in _ABILITIES if tools & names]
    cannot = [lacks for tools, _, lacks in _ABILITIES if lacks and not tools & names]
    return can, [*cannot, _NEVER]


def department_index(catalog: CatalogService, kinds: tuple[Kind, ...] = ()) -> str:
    """The store's main sections, both languages, with how many products each holds and the
    sections inside it. It is in every context and never dropped, so it bounds itself: a
    large store lists fewer inner sections, then none, and says so. A store with its own map
    (`kinds`) gets that instead, unless the map outgrew its share."""
    mapped = catalog_map(catalog, kinds)
    if mapped and estimate_tokens(mapped) <= MAX_INDEX_TOKENS:
        return mapped
    text = ""
    for inner in (8, 4, 0):
        text = _render_index(catalog, inner)
        if estimate_tokens(text) <= MAX_INDEX_TOKENS:
            break
    return text


def _render_index(catalog: CatalogService, inner: int) -> str:
    products = catalog.catalog.products
    names = {c.slug: c.name for c in catalog.catalog.categories}
    counts: Counter[str] = Counter()
    inside: dict[str, Counter[str]] = {}
    for product in products:
        if top := catalog.department(product):
            counts[top] += 1
            if product.category != top:
                inside.setdefault(top, Counter())[product.category] += 1
    if not counts:
        return ""

    def english(slug: str) -> str:
        return names[slug].en if slug in names else slug

    rows = []
    for slug, count in counts.most_common(MAX_DEPARTMENTS):
        arabic = names[slug].ar if slug in names else ""
        label = english(slug) + (f" / {arabic}" if arabic and arabic != english(slug) else "")
        # A store may give several of its sections the same name (per audience): once is enough.
        within = list(
            dict.fromkeys(english(s) for s, _ in inside.get(slug, Counter()).most_common())
        )
        if hidden := len(within) - inner if inner else 0:
            within = [*within[:inner], f"{hidden} more"] if hidden > 0 else within
        rows.append(f"- {label}: {count}" + (f" ({', '.join(within)})" if inner and within else ""))
    if (left := len(counts) - MAX_DEPARTMENTS) > 0:
        rows.append(f"- and {left} smaller sections")
    return (
        "# Store sections\nThe main sections and how many products each holds in the current "
        "catalog. Enough to say what the store sells; products and prices come from a search.\n"
        + "\n".join(rows)
    )


class Guide(BaseModel):
    """One on-demand guide: how to advise on a subject. It never holds prices or stock."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
    when: str = Field(min_length=1, max_length=160)  # one line: when it helps
    departments: list[str] = []  # catalog sections it belongs to; empty: any
    # What a visitor writes when they mean this subject, in any language; "gift*" also takes
    # words that begin so. It comes by itself then, on any page and before any product.
    words: list[str] = []
    text: str = Field(min_length=1)


class StoreGuide(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    profile: str = ""
    guides: dict[str, Guide] = {}
    kinds: tuple[Kind, ...] = ()  # the store's catalog map (catalog_map.toml)

    @classmethod
    def load(cls, folder: Path) -> StoreGuide:
        """profile.md and skills/index.toml ([key] when, departments) with skills/<key>.md.
        A guide or profile over its size stops startup: it would crowd out the rest."""
        path, index = folder / "profile.md", folder / "skills" / "index.toml"
        profile = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        _check_size("profile.md", profile, MAX_PROFILE_TOKENS)
        guides = {}
        if index.exists():
            for key, entry in tomllib.loads(index.read_text(encoding="utf-8")).items():
                if not re.fullmatch(r"[a-z0-9_]{1,40}", key):  # it names a file
                    raise ValueError(f"{index}: bad guide key {key!r}")
                text = (index.parent / f"{key}.md").read_text(encoding="utf-8").strip()
                _check_size(f"skills/{key}.md", text, MAX_GUIDE_TOKENS)
                guides[key] = Guide(key=key, text=text, **entry)
        return cls(profile=profile, guides=guides, kinds=load_kinds(folder / "catalog_map.toml"))

    def for_message(self, text: str) -> Guide | None:
        """The first guide, in the store's own order, whose words the visitor used."""
        said = normalize(text)
        return next((g for g in self.guides.values() if any(says(said, w) for w in g.words)), None)

    def for_section(self, slug: str | None, parents: Mapping[str, str | None]) -> Guide | None:
        """The guide of a catalog section, else of the nearest section above it."""
        seen = set()
        while slug and slug not in seen:
            if found := next((g for g in self.guides.values() if slug in g.departments), None):
                return found
            seen.add(slug)
            slug = parents.get(slug)
        return None


def says(said: str, word: str) -> bool:
    """Whether normalized text holds a word of a store's data file ("gift*": words so begun)."""
    # Arabic writes "and", "for", "with" and "the" onto the word itself.
    start = r"(?<!\w)(?:[وف])?(?:ال|لل|بال|ل|ب)?"
    end = "" if word.endswith("*") else r"(?!\w)"
    return re.search(start + re.escape(normalize(word.rstrip("*"))) + end, said) is not None


def _check_size(name: str, text: str, limit: int) -> None:
    if (tokens := estimate_tokens(text)) > limit:
        raise ValueError(f"{name} needs about {tokens} tokens (max {limit})")
