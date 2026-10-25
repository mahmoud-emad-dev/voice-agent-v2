# ADR 0005: Retrieval ladder, measured stage by stage (P4)

- Status: accepted
- Date: 2026-10-25
- Evidence: [RETRIEVAL.md](../RETRIEVAL.md) (all numbers), retrieval dev and held-out sets in
  `evals/retrieval/` (labels drafted, pending owner review)

## Context
From P3 the agent answers from the shop's data through tools, but free-text search was word
matching over the catalog: vague requests, Arabic dialects, Arabic spellings of brands and
paraphrases found nothing or the wrong thing, and the agent then said the shop had nothing.
P4 adds retrieval without assuming that "RAG" means a vector database, and keeps each stage
only if a frozen evaluation set shows it earns its place.

## Decision
1. **A ladder of separate stages**, each traced and switchable: filters on live data → query
   contract (raw, normalized lexical form, semantic form, identifiers) → exact ids → BM25 →
   dense → fusion → rule abstention → top k → EvidencePack.
2. **Filtering is not ranking.** The catalog service applies the tool's filters on live data;
   the ladder ranks inside that set. Price and stock in tool results are read from the catalog
   service at answer time, never from the index.
3. **Retrieval units**: one product (variants inside) per unit, never chunked; one policy
   section or FAQ entry per unit with its heading path, language and effective date. Products
   and policies have separate profiles.
4. **Products: `products-hybrid@v1`**: exact + BM25 (`full_v1` text, `ar_v1` normalization,
   aliases, k1 1.2, b 0.75) + `gemini-embedding-2` at 768 dims, 10 candidates each, DBSF with
   equal weights, top 5. **Policies: `policies-hybrid@v1`**, RRF k = 2, top 3.
   The lexical profiles are the development default and need no network.
5. **Exact in-process vector search** (numpy cosine) behind the retriever; the embedding
   provider behind `EmbeddingPort` with a Gemini adapter and an OpenAI-compatible adapter
   (OpenRouter or a local server). Vectors are stored per model, dims, template and text hash.
6. **No score threshold for abstention**: rules from shop knowledge (unsold brands and kinds of
   product) plus the model reading the evidence.
7. **No reranker.**
8. **A failed dense leg is a marked degrade**: the lexical leg answers, the result says
   `degraded: dense_unavailable` everywhere it is recorded; a rate limit is retried only within
   0.5 s; evaluation runs refuse degraded rows.
9. **EvidencePack** (ranked ids, scores, source, link, version, abstain reason, degraded flag)
   goes to the turn record with the full ladder trace; the model gets the compact tool result.
   Evidence reaches the model only as tool results, which are data in the tool protocol, not a
   new context section: retrieval is tool-driven, nothing is fetched before the model asks.

## Results
Dev (60 queries): hybrid hit@5 0.963, MRR 0.920, NDCG@5 0.886, constraint precision 0.947,
no-answer recall 0.67 at precision 1.0, no false abstain, p50 / p95 308 / 391 ms. Held-out
(60 queries, run once on the frozen configuration): hit@5 0.963, MRR 0.914, NDCG@5 0.881,
constraint precision 0.875, no-answer recall 0.50 at precision 1.0, no false abstain,
p50 / p95 311 / 457 ms. Dev and held-out agree: no sign of tuning to the dev set. Lexical
alone on held-out: 0.870 / 0.796 / 0.765, p95 15 ms. Tool and cart sets with retrieval-backed
search on the primary model: 47/48, as before retrieval.

## Options considered

| option | outcome | why |
|---|---|---|
| BM25 only | rejected as the main profile; kept as default and degrade path | hit@5 0.89, MRR 0.83; misses vague and dialect requests |
| dense only | rejected | same quality as hybrid on dev; no answer at all when the provider fails |
| hybrid, RRF | policies only | DBSF ranked products better (MRR 0.923 vs 0.904) on the same candidates |
| RRF k = 60 | rejected | never better than Qdrant's default k = 2 |
| weighted fusion | rejected | no repeatable gain (dense 1.5 / 2 / 3) |
| candidate depth 20 / 30 | rejected | no change on 177 products; 10 is enough |
| final k 3 / 8 | 5 kept | hit@3 = hit@5; 8 adds nothing |
| 3072 / 1536 dims | rejected | equal quality to 768; 4× / 2× the storage |
| other hosted embedding models | rejected | lower hit@5 or MRR on the same pipeline, and slower from this server |
| local bge-m3 (CPU) | rejected for now | 0.074 lower hit@5, 407 / 994 ms per query, 2.7 GB RSS |
| reranker | rejected for now | ordering is not the weak part (MRR 0.92); +0.46 / 0.67 s |
| cosine abstain threshold | rejected | no-answer and vague answerable scores overlap |
| lexical-first (skip dense when BM25 is confident) | rejected | only 13–27 % of queries skip it; p95 unchanged |
| Qdrant | not now | exact search over 177 units takes 0.04 ms; formulas already match Qdrant's |
| pgvector | not now | same; the retriever boundary keeps it possible |
| HyDE, multi-query, decomposition, agentic RAG, GraphRAG, SPLADE, ColBERT, semantic chunking | not built | no measured failure they address |

## Consequences
- Retrieval p95 with the hybrid profile is about 0.4 s against a 250 ms target: one embedding
  call over the network. Accepted and recorded (RETRIEVAL.md, Latency); the lexical profile is
  under 15 ms.
- A free-tier embedding quota is shared by everything using the key; production needs a paid
  or dedicated quota, or the degrade becomes frequent (it is visible when it happens).
- Changing the embedding model, dims, template or catalog text rebuilds vectors at startup
  (seconds from cache; about two minutes on the free tier for this catalog).
- Labels are drafts: every number above is pending the owner's label review.
- Open, not redesigned (held-out would be spent): model-generation requests for products the
  shop does not have ("S26 Ultra", "iPhone 17") still return the nearest models; a budget word
  without a number does not filter.
