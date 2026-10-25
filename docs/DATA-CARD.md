# Data card: demo-electronics catalog

The catalog the agent retrieves from in development and in the evaluations. It is a snapshot of
a demo electronics store ("Nabd Electronics", Saudi Arabia, SAR), built by
`scripts/build_fixture.py` from the store's catalog export and store texts.

## What it is

| | |
|---|---|
| Kind | Fixture snapshot of a demo store, imported from the store's export (not scraped). Rebuilt by the converter whenever the export changes. |
| Products | 177 (126 simple, 51 with variants), 139 variants, 27 categories under 6 parents, 25 brands |
| Variant axes | color (38 products), storage (15), watch case size (1), RAM (1) |
| Languages | Every product name, short text and description in English and Arabic. Arabic names keep Latin brand and model names ("جوال Samsung Galaxy S23 Ultra"), as Saudi stores write them. |
| Text size | name ≈ 7 words, short text ≈ 13 words, description ≈ 43 words (max 76) per language |
| Policies | 6 policies (shipping, returns, warranty, payment, orders, privacy) with 23 sections (10–52 words each), and 22 FAQ entries, both languages |
| Version | `version`: hash of all product data, changes whenever any product does. `snapshot`: date of the export. Policies carry `effective`. |

## Where the facts come from

| Products | Source | Provenance in the fixture |
|---|---|---|
| 55 devices (phones, laptops, tablets, watches, headphones, consoles, cameras, drones...) | Facts from Wikipedia and maker pages; photos from Wikimedia Commons | `provenance.source = "wikipedia"`, the article link, CC BY-SA 4.0 |
| 122 accessories (cables, chargers, keyboards, cases, stands...) | Amazon Berkeley Objects (CC BY 4.0) product records and photos | `provenance.source = "amazon-berkeley-objects"`, the record key, CC BY 4.0 |

Product copy (short text and description, both languages) was written by hand from the
source facts. Specifications are real; nothing was invented for a real product.

## What is demo data

- **Prices, sale prices, stock levels, ratings, review counts and `date` are demo values**, set
  by the store, not taken from any seller. They exist so tools and the cart can be tested.
- They play the part of the shop's **live facts**. The agent reads them from the catalog
  service when it answers, never from a search index; in a real deployment they come from the
  shop's API at answer time (P7).
- `fixture_tags` (budget, premium, gaming, gift...) are fixture metadata: the store's own tags
  plus a price band within each category. They are not a retrieval signal.
- `aliases` are hand-written Arabic spellings of brand and model words (سامسونج, ايفون,
  بلايستيشن) that the store does not write itself.
- `other_brands` and `other_categories` are shop knowledge: well-known brands (and their
  product lines, such as RTX) and kinds of product (fridges, printers, perfume...) the shop
  does not sell, in English and Arabic spellings, so the agent can say so instead of offering
  the nearest item. Written by hand in the converter.

## Gaps and limits

- **Freshness:** the devices are mostly 2018–2023 models (Galaxy S23 Ultra, iPhone 15 Pro,
  PlayStation 5). There are no 2025–2026 products yet; queries about newer models are
  no-answer cases for this catalog.
- Accessories are dominated by one brand (Amazon Basics, 112 of 177 products), so brand alone
  rarely narrows an accessory query.
- 32 products have no color; one has no specifications. No gender, size charts or fragrance
  attributes (this is not a fashion or perfume catalog).
- No per-product modification time: the snapshot date applies to every product.
- Policies are realistic examples written for the demo store, not a real offer.

## Retrieval units

- **Products:** one product (with its variants inside it) is one retrieval unit. A product's
  text is short (≈ 60 words with its description), so it is never split into chunks.
- **Policies:** one policy section, or one FAQ entry, is one unit, keeping the policy id, its
  title, the section heading, the language and the `effective` date.
