"""`vagent-knowledge`: build a site's `knowledge.json` from its reviewed files.

    vagent-knowledge SOURCES.toml [--check]

The sources file names the site, its product list and each reviewed file with its format:

    site = "shop"
    products = "products.csv"          # columns sku, name_en, name_ar
    product_pages = "data/p"           # optional: the storefront's product files
    output = "data-folder/knowledge.json"

    [[source]]
    format = "articles"
    path = "data/vs"

Relative paths are read from the file's own folder. The new book replaces the old one in one
step and the old one stays next to it as `knowledge.<revision>.json`, to go back to.
"""

import argparse
import csv
import json
import os
import tomllib
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from vagent.application.knowledge_build import READERS, Draft, Report, Specs, build_book
from vagent.domain.catalog import Localized
from vagent.domain.knowledge import KnowledgeBook


def build(config_file: Path) -> tuple[KnowledgeBook, Report, Path]:
    config = tomllib.loads(config_file.read_text(encoding="utf-8"))
    root = config_file.parent
    with (root / config["products"]).open(encoding="utf-8-sig", newline="") as f:
        names = {
            r["sku"]: Localized(en=r["name_en"], ar=r["name_ar"] or r["name_en"])
            for r in csv.DictReader(f)
        }

    def drafts() -> Iterator[Draft]:
        for source in config["source"]:
            yield from READERS[source["format"]](root / source["path"], source)

    output = root / config["output"]
    previous = (
        KnowledgeBook.model_validate_json(output.read_text(encoding="utf-8"))
        if output.exists()
        else None
    )
    pages = root / config["product_pages"] if "product_pages" in config else None
    book, report = build_book(
        config["site"],
        drafts(),
        names,
        built_at=datetime.now(UTC).isoformat(timespec="seconds"),
        specs=Specs(pages),
        previous=previous,
    )
    return book, report, output


def write(book: KnowledgeBook, output: Path) -> None:
    """Swap the book in atomically, keeping the one it replaces."""
    if output.exists():
        old = KnowledgeBook.model_validate_json(output.read_text(encoding="utf-8"))
        if old.revision == book.revision:
            return
        kept = output.with_name(f"{output.stem}.{old.revision}.json")
        kept.write_bytes(output.read_bytes())
    new = output.with_name(output.name + ".new")
    new.write_text(book.model_dump_json(indent=1), encoding="utf-8")
    os.replace(new, output)


def main() -> None:
    parser = argparse.ArgumentParser(prog="vagent-knowledge")
    parser.add_argument("sources", type=Path)
    parser.add_argument("--check", action="store_true", help="report only, write nothing")
    args = parser.parse_args()
    book, report, output = build(args.sources)
    if not args.check:
        write(book, output)
    summary = {
        "site": book.tenant_id,
        "revision": book.revision,
        "documents": len(book.docs),
        "passages": sum(len(d.passages) for d in book.docs),
        **asdict(report),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
