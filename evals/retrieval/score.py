"""Score a run file (from run.py) against a labelled set: the core retrieval metrics.

    uv run python -m evals.retrieval.score --set evals/retrieval/dev.jsonl --run RUN.jsonl

Answerable queries: hit, recall and precision at k, MRR and graded NDCG at k (relevant =
grade >= 2). No-answer queries: precision and recall of abstaining, and the false abstain
rate on answerable ones. Constraint precision: of the top k of each query with stated hard
filters, the share that satisfies all of them, judged here from the catalog file (price and
options on the same variant), independently of the product's own filter code; the mean over
those queries. Latency p50/p95 over the run's totals. A product id stands for its variants;
ranks are counted after duplicates are removed. Each metric is printed on its own.
"""

import argparse
import json
import re
from pathlib import Path
from typing import Any

from evals.retrieval import metrics as m

CATALOG = Path(__file__).parents[2] / "src/vagent/fixtures/demo-electronics/catalog.json"


def violations(p: dict[str, Any] | None, filters: dict[str, Any]) -> list[str]:
    """The stated hard filters a product breaks ([] = satisfies all)."""
    if p is None:
        return ["not_a_product"]
    out = [
        key
        for key, broken in (
            ("brand", "brand" in filters and p["brand"] not in filters["brand"]),
            ("category", "category" in filters and p["category"] not in filters["category"]),
            ("color", "color" in filters and filters["color"] not in p["colors"]),
            ("compat", not set(filters.get("compat", [])) <= set(p["compat"])),
            ("in_stock", bool(filters.get("in_stock")) and p["stock_status"] != "instock"),
        )
        if broken
    ]
    # Price and options on one variant: "512 GB under 4000" needs a 512 GB variant <= 4000.
    variants = p["variants"] or [{"options": {}, "price": p["price"]}]
    wanted = filters.get("options", {})

    def has(v: dict[str, Any], key: str, value: str) -> bool:
        if key in v["options"]:
            return bool(v["options"][key] == value)
        spec = p["specs"].get(f"{key}_gb") or p["specs"].get(key)  # stated as a spec only
        return spec is not None and re.match(rf"^{re.escape(value)}\b", str(spec)) is not None

    pool = [v for v in variants if all(has(v, k, val) for k, val in wanted.items())]
    if wanted and not pool:
        return [*out, "options"]
    pool = pool or variants
    if "price_max" in filters and not any(v["price"] <= filters["price_max"] for v in pool):
        out.append("price_max")
    if "price_min" in filters and not any(v["price"] >= filters["price_min"] for v in pool):
        out.append("price_min")
    return out


def constraint_precision(
    queries: list[dict[str, Any]], rows: dict[str, dict[str, Any]], k: int
) -> dict[str, Any]:
    products = {p["id"]: p for p in json.loads(CATALOG.read_text(encoding="utf-8"))["products"]}
    per_query: dict[str, float] = {}
    broken: dict[str, dict[str, list[str]]] = {}
    for q in queries:
        top = m.dedupe(rows[q["query_id"]]["ranked"])[:k]
        if not q.get("expected_filters") or not top:
            continue
        bad = {u: v for u in top if (v := violations(products.get(u), q["expected_filters"]))}
        per_query[q["query_id"]] = 1 - len(bad) / len(top)
        if bad:
            broken[q["query_id"]] = bad
    n = len(per_query)
    return {
        "constraint_precision": round(sum(per_query.values()) / n, 4) if n else None,
        "constraint_queries": n,
        "constraint_violations": broken,
    }


def score(queries: list[dict[str, Any]], rows: dict[str, dict[str, Any]], k: int) -> dict[str, Any]:
    answerable = [q for q in queries if not q["no_answer"]]
    sums = {"hit": 0.0, "recall": 0.0, "precision": 0.0, "mrr": 0.0, "ndcg": 0.0}
    for q in answerable:
        ranked = m.dedupe(rows[q["query_id"]]["ranked"])
        labels = q["relevance"]
        sums["hit"] += 1.0 if m.reciprocal_rank(ranked, labels, k) else 0.0
        sums["recall"] += m.recall_at(ranked, labels, k)
        sums["precision"] += m.precision_at(ranked, labels, k)
        sums["mrr"] += m.reciprocal_rank(ranked, labels)
        sums["ndcg"] += m.ndcg_at(ranked, labels, k)
    n = len(answerable) or 1
    abstain = [(q["no_answer"], bool(rows[q["query_id"]].get("abstained"))) for q in queries]
    totals = [rows[q["query_id"]]["latency_ms"]["total"] for q in queries]
    return {
        "n": len(queries),
        "answerable": len(answerable),
        **{f"{name}@{k}" if name != "mrr" else name: round(v / n, 4) for name, v in sums.items()},
        **m.no_answer_scores(abstain),
        **constraint_precision(queries, rows, k),
        "latency_ms": {"p50": m.percentile(totals, 50), "p95": m.percentile(totals, 95)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--set", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    queries = [json.loads(line) for line in args.set.read_text(encoding="utf-8").splitlines()]
    lines = args.run.read_text(encoding="utf-8").splitlines()
    rows = {r["query_id"]: r for r in map(json.loads, lines) if "query_id" in r}
    print(json.dumps(score(queries, rows, args.k), indent=1))


if __name__ == "__main__":
    main()
