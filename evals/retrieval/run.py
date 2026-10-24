"""Run a retrieval configuration over a query set and write a run file for scoring.

    uv run python evals/retrieval/run.py --set evals/retrieval/dev.jsonl \
        --products products-hybrid [--policies policies-hybrid] --out runs/<config>.jsonl

Profiles are names from src/vagent/retrieval.toml or JSON files (for experiments).

Each query goes to the product or the policy ladder by its `target` (the agent's model makes
that choice by picking a tool; "none" queries are product requests the shop cannot answer).
Filters are read from the text by the rule parser when the profile says so: the set holds
what a visitor typed, not tool arguments. A profile with a dense leg embeds the units once
(vectors cached under --vectors) and each query live; keys come from GEMINI_API_KEY or
OPENROUTER_API_KEY, a local server from EMBEDDINGS_BASE_URL.

The output is one JSON row per query (`ranked`, `scores`, `abstained`, `applied_filters`,
per-stage candidates, latencies and the trace), the format the scoring reads.
"""

import argparse
import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vagent.adapters.outbound.embeddings import make_embedder
from vagent.application.ports import EmbeddingPort, Embeddings, EmbedTask
from vagent.application.retrieval.dense import IndexBuild, build_index
from vagent.application.retrieval.documents import SearchDoc, policy_docs, product_docs
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.service import (
    DenseLeg,
    RetrievalResult,
    Retriever,
    policy_retriever,
    product_retriever,
)
from vagent.application.services.catalog import CatalogService
from vagent.bootstrap import load_retrieval_profiles
from vagent.domain.catalog import Catalog, PolicyBook

FIXTURE = Path(__file__).parents[2] / "src" / "vagent" / "fixtures" / "demo-electronics"
CACHE_QUERIES = False  # set by --cached-queries
ROUTES = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}


class CachedQueries:
    """Sweeps only: reuse query vectors from earlier runs of the same model (quality numbers
    are identical; latencies are not measured and the run says so)."""

    def __init__(self, inner: EmbeddingPort, path: Path) -> None:
        self.info, self._inner, self._path = inner.info, inner, path
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        self._known: dict[str, list[float]] = dict(json.loads(line) for line in lines)

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        if task == "document" or any(t not in self._known for t in texts):
            result = await self._inner.embed(texts, task)
            if task == "query":
                with self._path.open("a", encoding="utf-8") as f:
                    for text, vector in zip(texts, result.vectors, strict=True):
                        self._known[text] = vector
                        f.write(json.dumps([text, vector]) + "\n")
            return result
        return Embeddings([self._known[t] for t in texts], None)

    async def aclose(self) -> None:
        await self._inner.aclose()


# One embedder per model, shared by the product and policy legs: they share its quota.
_EMBEDDERS: dict[str, EmbeddingPort] = {}


async def dense_leg(
    profile: RetrievalProfile, docs: list[SearchDoc], vectors: Path
) -> tuple[DenseLeg | None, IndexBuild | None]:
    if not profile.dense.enabled:
        return None, None
    assert profile.dense.model and profile.dense.dims  # the profile validates this
    route = profile.dense.model.partition("/")[0]
    base_url, key_var = ROUTES.get(route, (os.environ.get("EMBEDDINGS_BASE_URL", ""), ""))
    space = f"{profile.dense.model}@{profile.dense.dims}"
    embedder = _EMBEDDERS.get(space) or make_embedder(
        profile.dense.model,
        profile.dense.dims,
        base_url=base_url,
        api_key=os.environ.get(key_var) if key_var else None,
        timeout_s=30,
        # Free tier: 100 texts a minute per model and project, shared with other users of
        # the key; stay under it.
        texts_per_minute=80 if route == "gemini" else None,
    )
    if CACHE_QUERIES and space not in _EMBEDDERS:
        cache = vectors / f"queries-{space.replace('/', '_').replace('@', '-')}.jsonl"
        embedder = CachedQueries(embedder, cache)
    _EMBEDDERS[space] = embedder
    index, build = await build_index(docs, embedder, vectors)
    return DenseLeg(index, embedder), build


def load_profile(name_or_path: str) -> RetrievalProfile:
    """A profile JSON file, or a profile name from src/vagent/retrieval.toml. Named profiles
    take their filters from the query text here (the set holds what visitors type)."""
    path = Path(name_or_path)
    if path.suffix == ".json":
        return RetrievalProfile.model_validate_json(path.read_text(encoding="utf-8"))
    profile = load_retrieval_profiles()[name_or_path]
    if profile.unit == "product":
        profile = profile.model_copy(update={"filter_extraction": "rules"})
    return profile


def meta(
    config_id: str, products: RetrievalProfile, corpus: str, build: IndexBuild | None
) -> dict[str, Any]:
    p = products
    return {
        "config_id": config_id,
        "corpus_version": corpus,
        "profile": p.label,
        "entity_template": p.template,
        "normalization": p.normalization.model_dump(),
        "filter_extraction": p.filter_extraction,
        "embedding_model": p.dense.model if p.dense.enabled else None,
        "embedding_dims": p.dense.dims if p.dense.enabled else None,
        "bm25": p.lexical.model_dump() if p.lexical.enabled else None,
        "candidate_depths": {
            **({"lexical": p.lexical.depth} if p.lexical.enabled else {}),
            **({"dense": p.dense.depth} if p.dense.enabled else {}),
        },
        "fusion": None if p.fusion.method == "none" else p.fusion.model_dump(),
        "reranker": p.rerank.model_dump() if p.rerank.enabled else None,
        "final_k": p.top_k,
        "abstain": p.abstain.model_dump(),
        "index_build": None if build is None else build.__dict__,
    }


def row(query_id: str, result: RetrievalResult) -> dict[str, Any]:
    t = result.trace
    stages: dict[str, Any] = {"lexical": t.lexical}
    if t.dense:
        stages["dense"] = t.dense
    if t.fusion != "none":
        stages["fused"] = t.fused
    if t.reranked is not None:
        stages["reranked"] = t.reranked
    return {
        "query_id": query_id,
        "ranked": [h.id for h in result.hits],
        "scores": [round(h.score, 6) for h in result.hits],
        "abstained": t.abstained,
        "applied_filters": t.filters,
        "stages": stages,
        "latency_ms": t.latency_ms,
        "trace": {
            "raw_query": t.raw_query,
            "lexical_query": t.lexical_query,
            "semantic_query": t.semantic_query,
            "identifiers": t.identifiers,
            "lang": t.lang,
            "filter_source": t.filter_source,
            "allowed": t.allowed,
            "exact": t.exact,
            "abstain_reason": t.abstain_reason,
            "profile": t.profile,
            "dense_model": t.dense_model,
            "query_tokens": t.query_tokens,
            "embed_attempts": t.embed_attempts,
            "embed_wait_ms": t.embed_wait_ms,
        },
        "dense_status": t.dense_status,
        "dense_error": t.dense_error,
        "degraded": t.degraded,
    }


async def run(args: argparse.Namespace) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    catalog = CatalogService(
        Catalog.model_validate_json((FIXTURE / "catalog.json").read_text(encoding="utf-8"))
    )
    book = PolicyBook.model_validate_json((FIXTURE / "policies.json").read_text(encoding="utf-8"))
    product_profile = load_profile(args.products)
    leg, build = await dense_leg(
        product_profile, product_docs(catalog, product_profile.template), args.vectors
    )
    budget = args.retry_budget
    products = product_retriever(catalog, product_profile, leg, embed_retry_budget_s=budget)
    policies: Retriever | None = None
    embedded = build is not None and not build.cached
    if args.policies:
        policy_profile = load_profile(args.policies)
        policy_leg, policy_build = await dense_leg(policy_profile, policy_docs(book), args.vectors)
        embedded |= policy_build is not None and not policy_build.cached
        policies = policy_retriever(book, policy_profile, policy_leg, embed_retry_budget_s=budget)
    queries = [
        json.loads(line) for line in args.set.read_text(encoding="utf-8").splitlines() if line
    ]
    if embedded and args.cool_down:
        # Let the per-minute quota window empty, so no query waits on it and query
        # latencies measure the provider, not the pacing.
        await asyncio.sleep(61)
    rows = []
    for q in queries:
        retriever = policies if q.get("target") == "policy" and policies else products
        rows.append(row(q["query_id"], await retriever.retrieve(q["query"])))
    config_id = args.config_id or args.out.stem
    return meta(config_id, product_profile, catalog.catalog.version, build), rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--set", type=Path, required=True)
    parser.add_argument("--products", required=True, help="profile name or JSON file")
    parser.add_argument("--policies", help="profile name or JSON file")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--vectors", type=Path, default=Path(".cache/vectors"))
    parser.add_argument("--config-id", help="default: the output file name")
    parser.add_argument(
        "--no-cool-down",
        dest="cool_down",
        action="store_false",
        help="do not wait a minute after embedding the units",
    )
    parser.add_argument(
        "--retry-budget",
        type=float,
        default=120.0,
        help="seconds a query may wait on rate-limit retries (the service default is 0.5)",
    )
    parser.add_argument(
        "--cached-queries",
        action="store_true",
        help="reuse query vectors from earlier runs (parameter sweeps; latency not measured)",
    )
    args = parser.parse_args()
    args.vectors.mkdir(parents=True, exist_ok=True)
    global CACHE_QUERIES
    CACHE_QUERIES = args.cached_queries
    head, rows = asyncio.run(run(args))
    # A run measures one configuration: a row whose dense leg failed measured another one
    # (lexical only), so such a run is refused, not written.
    failed = [r["query_id"] for r in rows if r["dense_status"] == "failed"]
    head["dense"] = {
        "failed": len(failed),
        "retried_queries": sum(r["trace"]["embed_attempts"] > 1 for r in rows),
        "retries": sum(max(0, r["trace"]["embed_attempts"] - 1) for r in rows),
        "wait_ms": round(sum(r["trace"]["embed_wait_ms"] for r in rows), 1),
    }
    if failed:
        raise SystemExit(f"dense leg failed on {len(failed)} queries {failed[:10]}: no run written")
    head["query_vectors"] = "cached" if args.cached_queries else "live"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"_meta": head}, *rows]
    args.out.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines), encoding="utf-8"
    )
    print(f"{len(rows)} queries -> {args.out}; dense: {head['dense']}")


if __name__ == "__main__":
    main()
