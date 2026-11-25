# Retrieval

How the agent finds products and policy passages for a visitor's words, what each stage is
for, the configuration we run and the numbers that chose it. Decisions: D-048 to D-055 in
[DECISIONS.md](DECISIONS.md) and [ADR 0005](adr/0005-retrieval-ladder.md). Data:
[DATA-CARD.md](DATA-CARD.md). Evaluation method: [EVALUATION.md](EVALUATION.md).

Rule: a retrieval stage stays only if the dev set shows it earns its place.

## The ladder

```text
search_products(query, category, brand, color, price, use, stock)        get_policy(topic, question)
  |                                                                           |
  A  filters on live data (CatalogService): what is allowed                   |
  |                                                                           |
  query contract: raw / lexical (normalized) / semantic (raw) / identifiers / language
  |
  exact ids (SKU, product id) ---------------------------------------------+ first
  lexical: BM25 over the unit text (ar_v1 normalization, aliases)          |
  dense: query embedding -> exact cosine over the unit vectors             |
  fusion: DBSF (products) / RRF k=2 (policies), equal weights              |
  abstain rules: unsold brand, unsold kind of product, nothing found      v
  top k -> EvidencePack (ids, ranks, provenance, versions) -> tool result (live price and stock)
```

Every stage is its own component (`application/retrieval/`) with its own candidates and
timing in the trace, and every one can be switched by the profile, so each is measured alone.

- **Filtering answers "what is allowed", ranking answers "what is relevant".** The catalog
  service applies the tool's filters on live data (price, stock, category with its
  subcategories, brand, colour, use) and the ladder ranks inside that set only.
- **Retrieval units.** A product (its variants inside it) is one unit: its text is short, so
  it is never chunked. A policy section and an FAQ entry are one unit each, keeping the policy
  id, heading path, language and effective date. Products and policies have separate profiles.
- **Searchable text** is a versioned template (`full_v1`: names in both languages, brand and
  category words, colours, short text, key specs, compatibility, description, features, spec
  values). No template contains price, stock or price bands.
- **Query contract.** The raw text is kept; the lexical form is normalized (Arabic letter
  forms, diacritics, Arabic-Indic digits, unit words such as "جيجا" → "gb"); identifiers
  (`NB-PH-001`, `S23`, `512GB`, `WH-1000XM4`) stay whole tokens and are also split into
  parts; the semantic form is the raw text (embedding models handle the script themselves).
  Both forms and the identifiers are traced.
- **Live facts.** Retrieval identifies products. Every price and stock level in a tool result
  is read from the catalog service when the tool answers, never from the index; a price change
  after indexing applies to the next query (tested).
- **No-answer.** There is no score threshold (below). The ladder abstains when the visitor
  names a brand or a kind of product the shop does not sell (`other_brands`,
  `other_categories` in the catalog), and the model is told to say so; otherwise it returns the
  nearest products and the model reads them (the evaluation's no-answer cases check both).
- **Degrade.** If the query embedding fails (timeout, rate limit after a bounded wait, provider
  error), a hybrid profile answers from the lexical leg alone and marks the result
  `degraded: dense_unavailable` in the trace, the evidence pack and the log. A dense-only
  profile raises. Evaluation runs refuse any degraded row.

## Configuration

`src/vagent/retrieval.toml`, selected by `VAGENT_RETRIEVAL__PRODUCTS_PROFILE` /
`__POLICIES_PROFILE`:

| profile | legs | depth | fusion | top k |
|---|---|---|---|---|
| `products-lexical@v1` (development default) | exact + BM25 (k1 1.2, b 0.75), `full_v1` | 10 | none | 5 |
| **`products-hybrid@v2`** | exact + BM25 + `gemini-embedding-2` at 768 dims | 10 + 10 | DBSF, lexical weight 0.5 | 5 |
| `policies-lexical@v1` | BM25 | 10 | none | 3 |
| `policies-hybrid@v1` | BM25 + `gemini-embedding-2` at 768 dims | 10 + 10 | RRF k = 2 | 3 |

`products-hybrid@v2` (half lexical weight) against v1 (equal weights), nDCG@5: dev .886 → .888,
heldout .883 → .902, golden_v2 .960 → .968, release_r1 .940 → .936; on a 59-query Arabic and
English set over a WooCommerce shop's synchronized catalog, two disjoint halves .930 → .943 and
.916 → .966. Filters, abstention and hit@5 are unchanged on every set. Stop words on product text
were tried too and not kept: they lowered heldout and release_r1.

Reranker: off. Abstain thresholds: none (rules only). Unit vectors are stored per model, dims,
template and text hash (`VAGENT_RETRIEVAL__VECTOR_DIR`); changing any of them rebuilds them at
startup. The query embedding has a 1.5 s timeout and at most 0.5 s of rate-limit retries.

## Evidence (dev set, labels pending owner review)

The retrieval dev set (`evals/retrieval/dev.jsonl`, 60 queries: 54 answerable, 6 no-answer;
English, MSA, Egyptian, Gulf, mixed and Arabizi) was written and frozen before tuning, with
graded labels per unit. The held-out set (60 more) was sealed until the configuration was
frozen and run once. One answerable query moves hit@5 by about 0.02: smaller gaps are noise.
Filters in these runs come from the visitor's words by a rule parser, since the set holds what
visitors type, not tool arguments.

### Each leg, and fused

| configuration | hit@5 | MRR | NDCG@5 | R@5 | constraint P | no-answer R / P | false abstain | p50 / p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BM25 only, simple folding, no filters (floor) | 0.76 | 0.67 | 0.61 | 0.66 | 0.44 | 0.00 | 0.11 | 0.2 / 0.8 |
| BM25 + `ar_v1` + aliases + filters, before unsold rules | 0.889 | 0.829 | 0.785 | 0.816 | 0.943 | 0.50 / 0.43 | 0.074 | 3.6 / 10.8 |
| **lexical@v1** (with unsold rules) | 0.889 | 0.829 | 0.784 | 0.816 | 0.943 | 0.67 / 0.50 | 0.074 | 3.8 / 10.3 |
| dense only (`gemini-embedding-2`@768) | 0.963 | 0.914 | 0.903 | 0.897 | 0.947 | 0.67 / 1.00 | 0 | 305 / 409 |
| **hybrid@v1** (DBSF, 10 + 10) | 0.963 | 0.920 | 0.886 | 0.892 | 0.947 | 0.67 / 1.00 | 0 | 308 / 391 |

Hybrid@v1 is the frozen run with live query embeddings (60/60 dense legs succeeded, no
retries). The sweep rows below used cached query vectors, so their quality is exact and their
latency is not measured.

### Held-out (run once, on the frozen configuration)

| configuration | hit@5 | MRR | NDCG@5 | R@5 | constraint P | no-answer R / P | false abstain | p50 / p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **hybrid@v1** | 0.963 | 0.914 | 0.881 | 0.904 | 0.875 | 0.50 / 1.00 | 0 | 311 / 457 |
| lexical@v1 (the degrade path) | 0.870 | 0.796 | 0.765 | 0.807 | 0.857 | 0.50 / 0.75 | 0.02 | 4.2 / 15.5 |

Dev and held-out agree for the hybrid (hit@5 0.963 on both, MRR 0.920 vs 0.914), so the
aliases and rules written from dev failures did not overfit. Egyptian requests gain most from
the dense leg (hit@5 0.71 → 1.00). Left open, deliberately without a change (a change made
because of held-out would spend it): newer models of a line the shop sells ("S26 Ultra",
"iPhone 17", "PS5 Digital") return the nearest models instead of "not sold"; one category
filter too narrow (gaming headset); items over a stated budget below rank 1 in two queries.

### End to end (tool and cart sets with retrieval-backed search)

`tool_v0` + `cart_v0` (48 cases) on the primary model with `products-hybrid@v1` and
`policies-hybrid@v1`: **47/48**, the same as before retrieval (the one failure is the known
case where the model first invents a colour option, is refused and then proposes correctly).
Free-text searches went through the ladder (search call p50 / p95 179 / 282 ms, none
degraded); filter-only searches stayed at 1–2 ms. Turn p50 / p95 2.5 / 4.8 s.

### Release check: hard constraints from the visitor's words

`evals/retrieval/release_r1.jsonl` (27 queries, frozen before the fixes, run once before and
once after; rule-parser filters, hybrid ladder): constraint precision 0.436 → 0.955, hit@5
0.818 → 0.955, MRR 0.796 → 0.955, NDCG@5 0.785 → 0.940. The fixes are rule and vocabulary
changes only: product lines name their brand ("Galaxy", "ايفون"), Gulf "قيقا" and a capacity
without a unit name a storage size, "from X to Y" is a price range, a word several categories
share counts only when nothing more specific is named ("سماعة رأس"), an accessory keeps the
brand that makes it, and a console's cases and docks are gaming accessories. No indexed text
changed, so no vector changed. Local retrieval work stays about 6 ms at p50 (filter reading
about 4 ms); the rest of the latency is the hosted query embedding.

Known limits: a newer model of a line the shop sells ("iPhone 17", "Galaxy Z Fold 5") still
returns the nearest models instead of "not sold" (no-answer recall 0/5 on this set; it needs
knowledge of model generations, not a rule); a bare "Switch" is not read as the console,
because it also names light switches; a storage size with no unit or capacity word ("Quest 3
512") stays text for ranking.

### What each stage fixed

- **Filters, normalization and aliases**, not BM25 itself, made the lexical leg: constraint
  precision 0.44 → 0.94 and MRR 0.67 → 0.83. Shoppers' words for categories ("جوال",
  "لابتوب"), Arabic brand spellings ("سامسونج") and unit words were the largest gains; a
  regex for Arabic diacritics that also removed Arabic-Indic digits was found and fixed here.
- **Dense** fixed vague and dialect requests that share no words with the product text:
  Egyptian hit@5 0.73 → 0.91, Gulf 0.80 → 1.00, policy questions 0.60 → 1.00, and every false
  "nothing found" (0.074 → 0).
- **Hybrid** ties dense on hit@5 and recall (DBSF MRR 0.920 vs 0.914; NDCG@5 0.886 vs 0.903):
  it does not beat dense on quality. It is kept because the lexical leg answers alone when the
  embedding provider fails (lexical hit@5 0.89), and because exact names, SKUs and
  code-switched model words are where lexical is strongest.
- **Unsold rules** raised no-answer recall 0.33 → 0.67 at precision 1.0 with no false abstain.

### Fusion, depth, weights, final k

| fusion (10 + 10 unless noted) | MRR | NDCG@5 |
|---|---:|---:|
| DBSF | 0.923 | 0.896 |
| DBSF 20 + 20 / 30 + 30 | 0.923 | 0.892 / 0.891 |
| RRF k = 2 (Qdrant's default) | 0.904 | 0.885 |
| RRF k = 5 / 20 / 61 | 0.904 | 0.884 |

- Both fusions follow Qdrant's documented formulas (RRF `1/(k + rank)` with rank from 0;
  DBSF mean ± 3 sample standard deviations, not clipped), so a value chosen here keeps its
  meaning in Qdrant. The old `k = 60` habit was never better than `k = 2`.
- **Depth** 10, 20 or 30 per leg changes hit@5 by 0 and NDCG@5 by at most 0.006: 10 is enough
  for 177 products.
- **Weights**: dense 1.5 / 2 / 3 gave no repeatable gain (MRR 0.911 / 0.901 / 0.904): equal.
- **Final k**: hit@3 = hit@5 = 0.963; recall@5 0.90 vs @3 0.85; 8 adds nothing. 5 to the
  model, the reply names about 3.
- **Policies** (5 dev queries, too few to rank): BM25 hit@5 0.60 / MRR 0.50; dense 1.00 /
  0.77; RRF k=2 hybrid 1.00 / 0.73; DBSF 1.00 / 0.71. RRF hybrid is used for the same
  resilience reason as products.

### Embedding model and dimensions (lab pipeline, no filters)

| model (route) | dense hit@5 | MRR | query p50 / p95 ms from the server |
|---|---:|---:|---:|
| **gemini-embedding-2 @768** (Gemini API) | 0.944 | 0.860 | 300 / 396 |
| gemini-embedding-2 @3072 / @1536 / @256 | 0.944 / 0.944 / 0.889 | 0.861 / 0.858 / 0.810 | |
| gemini-embedding-001 @768 (Gemini API) | 0.944 | 0.843 | 260 / 342 |
| voyage-4-large / voyage-4 / voyage-4-lite @1024 (OpenRouter) | 0.889 / 0.870 / 0.852 | 0.836 / 0.822 / 0.771 | 386 / 477 (large) |
| text-embedding-3-large @3072 / 3-small @1536 (OpenRouter) | 0.907 / 0.852 | 0.797 / 0.737 | 510 / 854 |
| qwen3-embedding-8b (OpenRouter) | 0.889 | 0.806 | 979 / 11 185 |
| bge-m3 (local CPU, 4 threads; = OpenRouter copy) | 0.870 | 0.807 | 407 / 994 |

768 dimensions lose nothing against 3072 (the model's own truncation) and store 4× less.

### Reranker

Off. The packet's condition (good recall, weak ordering) does not hold on our pipeline: hit@5
is 0.963 and MRR 0.92, and the misses left are filter or candidate misses a reranker cannot
recover (a parser filter to laptops for "my neck hurts from looking down at my laptop"; no
relevant item in any list for "cheap gift"). On the lab pipeline without filters (base MRR
0.866), a hosted reranker over the top 10 raised MRR to 0.940 for +455 / +667 ms (p50 / p95)
and about $0.00007 a query; the cheaper one lost two hits; one was worse overall. It stays a
later option for a larger catalog whose ordering is weak.

### Abstention threshold

None. Top dense scores of no-answer queries (0.58–0.66) overlap those of answerable vague
queries (0.57–0.68): any cosine cut that catches "do you have fridges?" also declines "my neck
hurts" (a laptop stand). Thresholds are therefore not hard-coded; no-answer comes from shop
knowledge (unsold brands and kinds) and from the model reading the evidence.

### Latency

Measured on the server, warm process:

| stage | p50 | p95 |
|---|---:|---:|
| normalize + filters + exact + BM25 + fusion | ~4 ms | ~11 ms |
| exact cosine over 177 × 768 | 0.04 ms | |
| query embedding (`gemini-embedding-2`, Gemini API) | 300 ms | 368–409 ms |
| **hybrid@v1 total** | 308 ms | 391 ms |

The packet's target is 250 ms p95 for retrieval. **The hybrid profile misses it** because one
network round trip to the embedding provider takes ~300 ms from this server; the search itself
is under 1 % of it. What was tried:

- a shared HTTP client and a warm connection: already in place (the 300 ms is the call);
- a lower dimension: no effect on the call time (768 kept for size);
- a local model (bge-m3 on 4 CPU threads): 407 / 994 ms, 2.7 GB RSS and 0.074 lower hit@5;
- `gemini-embedding-001`: 260 / 342 ms, still over the target, lower MRR;
- skipping the dense leg when BM25 is confident (top-1 / top-2 score ratio): equal quality,
  but only 13–27 % of queries skip it, so p95 does not move;
- a per-process cache of query vectors (kept: repeated questions cost no second call).

Accepted deviation: retrieval p95 ≈ 0.4 s with the hybrid profile; the lexical profile is
under 11 ms. In a spoken turn retrieval runs inside a tool call whose model turn already takes
2–3 s, so 0.3 s is about a tenth of it. Revisit with a faster local model or provider route,
or when the voice phase measures first-audio latency end to end.

## Resources and cost (177 products, 45 policy units)

| | lexical@v1 | hybrid@v1 |
|---|---|---|
| index build at startup | 0.2 s | 0.2 s from cached vectors; first build 121 s on the free tier (paced at 80 texts/min), 59 k tokens |
| memory | +1.4 MB RSS | +5.9 MB RSS |
| vectors on disk | — | 0.54 MB products + 0.14 MB policies (float32) |
| per query | CPU only | one embedding call, ~10–30 tokens: about $0.000004 at list price ($0.20 per M), free on the free tier |
| full re-embed of the catalog | — | about $0.012 at list price |

Exact in-process cosine is a valid index far beyond this catalog (lab: 10 k × 768 in 4 ms,
50 k × 1024 in 14 ms), so no vector database runs in P4.

## Trace

Each search call's record (turn record schema 5, on the tool call) holds: the evidence pack
(query, profile and version, corpus version, ranked ids with score, title, source, link and
version; abstain reason; degraded flag), the lexical and semantic query, identifiers,
language, the filters and where they came from, how many units the filters allowed, exact
hits, lexical and dense candidates with scores, the embedding model and dims, query tokens,
dense status, embedding attempts and waits, the fusion method and fused order, the reranker
(none) and the latency of each stage. No unit text is stored.

## Later options (not built; each needs a measured failure first)

Qdrant or pgvector (when the catalog or tenants outgrow in-process search; the fusion formulas
already match Qdrant's), a reranker (weak ordering on a larger catalog), multi-query or
query rewriting, HyDE, query decomposition, agentic retrieval, GraphRAG, learned sparse
retrieval (SPLADE), late interaction (ColBERT), semantic chunking.
