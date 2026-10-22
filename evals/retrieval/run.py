"""Run a retrieval configuration over a query set and write a run file for scoring.

    uv run python evals/retrieval/run.py --set evals/retrieval/dev.jsonl \
        --products PROFILE.json [--policies PROFILE.json] --out runs/<config>.jsonl

Each query goes to the product or the policy ladder by its `target` (the agent's model makes
that choice by picking a tool; "none" queries are product requests the shop cannot answer).
Filters are read from the text by the rule parser when the profile says so: the set holds
what a visitor typed, not tool arguments. The output is one JSON row per query (`ranked`,
`scores`, `abstained`, `applied_filters`, per-stage candidates, latencies and the trace),
the format `metrics.py` and the comparison reports read.
"""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.service import (
    RetrievalResult,
    Retriever,
    policy_retriever,
    product_retriever,
)
from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import Catalog, PolicyBook

FIXTURE = Path(__file__).parents[2] / "src" / "vagent" / "fixtures" / "demo-electronics"


def load_profile(path: Path) -> RetrievalProfile:
    return RetrievalProfile.model_validate_json(path.read_text(encoding="utf-8"))


def meta(config_id: str, products: RetrievalProfile, corpus: str) -> dict[str, Any]:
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
        },
    }


async def run(
    rows: list[dict[str, Any]], products: Retriever, policies: Retriever | None
) -> list[dict[str, Any]]:
    out = []
    for q in rows:
        retriever = policies if q.get("target") == "policy" and policies else products
        out.append(row(q["query_id"], await retriever.retrieve(q["query"])))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--set", type=Path, required=True)
    parser.add_argument("--products", type=Path, required=True)
    parser.add_argument("--policies", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--config-id", help="default: the output file name")
    args = parser.parse_args()

    catalog = CatalogService(
        Catalog.model_validate_json((FIXTURE / "catalog.json").read_text(encoding="utf-8"))
    )
    book = PolicyBook.model_validate_json((FIXTURE / "policies.json").read_text(encoding="utf-8"))
    product_profile = load_profile(args.products)
    products = product_retriever(catalog, product_profile)
    policies = policy_retriever(book, load_profile(args.policies)) if args.policies else None
    queries = [
        json.loads(line) for line in args.set.read_text(encoding="utf-8").splitlines() if line
    ]
    rows = asyncio.run(run(queries, products, policies))
    config_id = args.config_id or args.out.stem
    args.out.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"_meta": meta(config_id, product_profile, catalog.catalog.version)}, *rows]
    args.out.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines), encoding="utf-8"
    )
    print(f"{len(rows)} queries -> {args.out}")


if __name__ == "__main__":
    main()
