"""Build a site's fact book from its published product files.

    python scripts/build_facts.py --site shop --pages <folder of <sku>.json> --out facts.json

With `--skus` (one id per line) files of products the shop does not list are left out. The
file is replaced in one step, and only when a fact changed.
"""

import argparse
import json
from pathlib import Path

from vagent.application.services.facts import build_book
from vagent.domain.facts import FactBook


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True)
    parser.add_argument("--pages", type=Path, required=True)
    parser.add_argument("--skus", type=Path)
    parser.add_argument("--types", type=Path, help='JSON lines of {"sku": ..., "type": ...}')
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    pages = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.pages.glob("*.json"))]
    listed = args.skus.read_text().split() if args.skus else [str(p.get("sku", "")) for p in pages]
    rows = map(json.loads, args.types.read_text().splitlines()) if args.types else ()
    types = {str(row["sku"]).upper(): row["type"] for row in rows if row.get("type")}
    book = build_book(args.site, pages, {sku.upper() for sku in listed}, types)
    old = FactBook.model_validate_json(args.out.read_bytes()) if args.out.exists() else None
    if old is None or old.revision != book.revision:
        partial = args.out.with_suffix(".tmp")
        partial.write_text(book.model_dump_json(exclude_none=True), encoding="utf-8")
        partial.replace(args.out)
    changed = sum(1 for k, v in book.products.items() if not old or old.products.get(k) != v)
    print(f"{args.site}: {len(book.products)} products, {changed} changed, {book.revision}")


if __name__ == "__main__":
    main()
