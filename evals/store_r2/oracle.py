"""The live shop as the suite's answer key: products, categories and policy pages read from
the WooCommerce Store API (public, no auth) when the run starts.

Tasks never name a product, price or SKU. Each carries an oracle spec ("the priciest phone
of the brand with the most phones") that is resolved here against whatever catalog the shop
has now, so the same suite re-runs unchanged after the catalog is replaced. A spec that
finds nothing on the current catalog resolves to None and the task is recorded as skipped.
"""

import html
import itertools
import json
import re
import statistics
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

# Cloudflare in front of the shop refuses the default Python user agent.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130"

# How a Saudi visitor writes common brand names; anything else is written as the shop does.
BRAND_AR = {
    "apple": "أبل",
    "samsung": "سامسونج",
    "google": "قوقل",
    "sony": "سوني",
    "microsoft": "مايكروسوفت",
    "xiaomi": "شاومي",
    "huawei": "هواوي",
    "lenovo": "لينوفو",
    "nintendo": "نينتندو",
    "bose": "بوز",
}


def http_json(url: str, headers: dict[str, str] | None = None) -> tuple[Any, dict[str, str]]:
    """GET JSON; the shop's proxy sometimes answers 5xx for a moment, so try four times."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT} | (headers or {}))
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))
    raise AssertionError("unreachable")


def _int_price(value: str | None) -> int | None:
    return round(float(value)) if value not in (None, "") else None


@dataclass(frozen=True)
class Product:
    id: int
    sku: str
    name: str
    price: int
    regular_price: int
    in_stock: bool
    categories: frozenset[str]
    brand: str | None  # slug
    brand_name: str | None
    text: str  # lower-cased name + descriptions, for need/keyword oracles
    storage: tuple[tuple[str, int], ...] = ()  # (option label, price) per storage variation

    @property
    def short_name(self) -> str:
        """The name without its brand and bracketed parts ("Galaxy S23 Ultra")."""
        name = re.sub(r"\(.*?\)", "", self.name).strip()
        if self.brand_name and name.lower().startswith(self.brand_name.lower() + " "):
            name = name[len(self.brand_name) + 1 :]
        return re.sub(r"\s+", " ", name)

    @property
    def aliases(self) -> list[str]:
        """Ways a reply can name this product: the full name or its first three words."""
        full = self.name.split(" / ")  # bilingual names "English / عربي"
        words = self.short_name.split(" / ")[0].split()
        return [a.lower() for a in [*full, " ".join(words[:3])] if len(a) >= 4]


@dataclass
class Catalog:
    products: list[Product]
    parents: dict[str, str | None]  # category slug -> parent slug
    category_names: dict[str, str]
    policy: dict[str, str]  # page slug -> plain text
    prices: set[int] = field(default_factory=set)  # every price the shop shows

    def by_sku(self, sku: str) -> Product | None:
        """A product by its SKU or one of its variations' SKUs (parent SKU + suffix)."""
        for p in self.products:
            if sku == p.sku or sku.startswith(p.sku + "-"):
                return p
        return None

    def tree(self, slug: str) -> set[str]:
        out = {slug}
        changed = True
        while changed:
            changed = False
            for child, parent in self.parents.items():
                if parent in out and child not in out:
                    out.add(child)
                    changed = True
        return out

    def in_categories(self, slugs: list[str]) -> list[Product]:
        """Products in the first candidate category (and its children) the shop has."""
        for slug in slugs:
            if slug in self.parents:
                tree = self.tree(slug)
                found = [p for p in self.products if p.categories & tree]
                if found:
                    return found
        return []


def load_catalog(store: str) -> Catalog:
    api = store.rstrip("/") + "/wp-json/wc/store/v1"
    raw: list[dict[str, Any]] = []
    variations: list[dict[str, Any]] = []
    for kind, sink in (("", raw), ("&type=variation", variations)):
        page = 1
        while True:
            batch, headers = http_json(f"{api}/products?per_page=100&page={page}{kind}")
            sink.extend(batch)
            if page >= int(headers.get("x-wp-totalpages", "1")):
                break
            page += 1
    cats, _ = http_json(f"{api}/products/categories?per_page=100")
    by_id = {c["id"]: c["slug"] for c in cats}
    parents = {c["slug"]: by_id.get(c["parent"]) for c in cats}
    names = {c["slug"]: html.unescape(c["name"]) for c in cats}

    storage: dict[int, list[tuple[str, int]]] = {}
    prices: set[int] = set()
    for v in variations:
        price = _int_price(v["prices"]["price"])
        if price is None:
            continue
        prices.add(price)
        regular = _int_price(v["prices"]["regular_price"])
        if regular is not None:
            prices.add(regular)
        m = re.search(r"Storage:\s*([^,]+)", v.get("variation") or "")
        if m and v.get("parent"):
            storage.setdefault(v["parent"], []).append((m.group(1).strip(), price))

    products = []
    for p in raw:
        price = _int_price(p["prices"]["price"])
        if price is None:
            continue
        regular = _int_price(p["prices"]["regular_price"]) or price
        prices.update({price, regular})
        rng = p["prices"].get("price_range") or {}
        prices.update(x for x in map(_int_price, rng.values()) if x is not None)
        brands = p.get("brands") or []
        text = " ".join([p["name"], p.get("short_description", ""), p.get("description", "")])
        products.append(
            Product(
                id=p["id"],
                sku=p["sku"],
                name=html.unescape(p["name"]),
                price=price,
                regular_price=regular,
                in_stock=bool(p["is_in_stock"]),
                categories=frozenset(c["slug"] for c in p["categories"]),
                brand=brands[0]["slug"] if brands else None,
                brand_name=html.unescape(brands[0]["name"]) if brands else None,
                text=html.unescape(re.sub(r"<[^>]+>", " ", text)).lower(),
                storage=tuple(sorted(storage.get(p["id"], []), key=lambda s: s[1])),
            )
        )

    policy: dict[str, str] = {}
    pages, _ = http_json(
        store.rstrip("/") + "/wp-json/wp/v2/pages?per_page=100&_fields=slug,content"
    )
    for page in pages:
        text = re.sub(r"<[^>]+>", " ", page["content"]["rendered"])
        policy[page["slug"]] = re.sub(r"\s+", " ", html.unescape(text))
        prices.update(int(n) for n in re.findall(r"\b\d+\b", policy[page["slug"]]))
    return Catalog(products, parents, names, policy, prices)


# ---- oracle specs --------------------------------------------------------------------


@dataclass
class Resolved:
    """What a spec found: words for the task's messages and the products it expects."""

    vars: dict[str, str] = field(default_factory=dict)
    targets: list[Product] = field(default_factory=list)
    within: list[Product] = field(default_factory=list)  # all a listing may show
    value: str | None = None  # a policy fact the reply must state
    price: int | None = None  # the price the reply must state
    max_price: int | None = None
    in_stock: bool | None = None


def _brand_vars(p: Product) -> dict[str, str]:
    brand = p.brand_name or ""
    slug = p.brand or ""
    return {"brand": brand, "brand_ar": BRAND_AR.get(slug, brand), "brand_slug": slug}


def _ranked_brands(products: list[Product]) -> list[str]:
    """Brands by how many of these products they have (most first, then by name)."""
    counts: dict[str, int] = {}
    for p in products:
        if p.brand:
            counts[p.brand] = counts.get(p.brand, 0) + 1
    return sorted(counts, key=lambda b: (-counts[b], b))


def _pick_brand(pool: list[Product], spec: dict[str, Any], min_count: int = 1) -> list[Product]:
    """The pool narrowed to the spec's brand rank (0 = brand with most products)."""
    if "brand_rank" not in spec:
        return pool
    ranked = [b for b in _ranked_brands(pool) if sum(p.brand == b for p in pool) >= min_count]
    rank = spec["brand_rank"]
    return [p for p in pool if p.brand == ranked[rank]] if rank < len(ranked) else []


def _model_number(p: Product) -> int:
    """The generation in a model name: 15 in "iPhone 15 Pro", 23 in "Galaxy S23 Ultra"."""
    m = re.search(r"(\d{1,3})", p.short_name)
    return int(m.group(1)) if m else -1


def _product_vars(p: Product) -> dict[str, str]:
    name = re.sub(r"\s+", " ", re.sub(r"\(.*?\)", "", p.name.split(" / ")[0])).strip()
    return {"name": name} | _brand_vars(p)


def resolve(spec: dict[str, Any], cat: Catalog) -> Resolved | None:
    kind = spec["kind"]
    pool = cat.in_categories(spec.get("category", [])) if "category" in spec else cat.products
    if spec.get("in_stock") is not None:
        pool = [p for p in pool if p.in_stock == spec["in_stock"]]

    if kind in ("product", "variant"):
        if kind == "variant":
            pool = [p for p in pool if len(p.storage) >= 2]
        pool = _pick_brand(pool, spec)
        if not pool:
            return None
        cheapest = spec.get("select", "priciest") == "cheapest"
        p = sorted(pool, key=lambda x: (x.price, x.sku), reverse=not cheapest)[0]
        r = Resolved(vars=_product_vars(p), targets=[p], price=p.price, in_stock=p.in_stock)
        if kind == "variant":
            label, price = p.storage[-1]  # the largest (dearest) storage option
            r.vars["storage"], r.price = label, price
        return r

    if kind == "latest":
        pool = _pick_brand(pool, spec, min_count=2)
        if not pool:
            return None
        top = max(map(_model_number, pool))
        targets = [p for p in pool if _model_number(p) == top]
        return Resolved(vars=_brand_vars(targets[0]), targets=targets, within=pool)

    if kind in ("set", "brand_category"):
        pool = _pick_brand(pool, spec)
        if not pool:
            return None
        return Resolved(vars=_brand_vars(pool[0]), targets=pool, within=pool)

    if kind == "price_range":
        if len(pool) < 2:
            return None
        step = spec.get("round", 100)
        bound = -(-int(statistics.median(p.price for p in pool)) // step) * step
        targets = [p for p in pool if p.price <= bound]
        return Resolved(vars={"max": str(bound)}, targets=targets, within=targets, max_price=bound)

    if kind == "stock":
        out = [p for p in pool if not p.in_stock] or [p for p in cat.products if not p.in_stock]
        chosen = sorted(out or pool, key=lambda x: (-x.price, x.sku))
        if not chosen:
            return None
        p = chosen[0]
        return Resolved(vars=_product_vars(p), targets=[p], in_stock=p.in_stock)

    if kind == "pair":
        pool = _pick_brand(pool, spec, min_count=2)
        two = sorted(pool, key=lambda x: (-x.price, x.sku))[:2]
        if len(two) < 2:
            return None
        names = {"a": _product_vars(two[0])["name"], "b": _product_vars(two[1])["name"]}
        return Resolved(vars=names, targets=two)

    if kind == "text":
        words = [w.lower() for w in spec["keywords"]]
        targets = [p for p in pool if any(w in p.text for w in words)] or (
            pool if spec.get("fallback_category") else []
        )
        return Resolved(targets=targets, within=targets) if targets else None

    if kind == "accessory":
        return _accessory(spec, cat)

    if kind == "absent":
        sold = " ".join(p.text for p in cat.products)
        for cand in spec["candidates"]:
            if cand["brand"].lower() not in sold:
                return Resolved(vars={"name": cand["name"]})
        return None

    if kind == "policy":  # the first candidate page the shop has, and its fact
        text = next((cat.policy[p] for p in spec["pages"] if p in cat.policy), "")
        m = re.search(spec["pattern"], text, re.IGNORECASE)
        return Resolved(value=m.group(1)) if m else None

    if kind == "none":
        return Resolved()
    raise ValueError(f"unknown oracle kind {kind!r}")


def _accessory(spec: dict[str, Any], cat: Catalog) -> Resolved | None:
    """A device family the shop sells accessories for: a word pair from a device's name
    ("Nintendo Switch", "iPad Pro") that appears in the names of other shop products."""
    devices = cat.in_categories(spec["devices"])
    device_skus = {p.sku for p in devices}
    families: dict[str, list[Product]] = {}
    for d in devices:
        words = re.sub(r"\(.*?\)", "", d.name).split()
        for a, b in itertools.pairwise(words):
            fam = f"{a} {b}"
            if not re.fullmatch(r"[A-Za-z][\w.-]+ [A-Za-z0-9][\w.-]*", fam):
                continue
            hits = [
                p
                for p in cat.products
                if p.sku not in device_skus and fam.lower() in p.name.lower()
            ]
            if hits:
                families[fam] = hits
    ranked = sorted(families, key=lambda f: (-len(families[f]), f))
    rank = spec.get("rank", 0)
    if rank >= len(ranked):
        return None
    fam = ranked[rank]
    return Resolved(vars={"family": fam}, targets=families[fam], within=families[fam])
