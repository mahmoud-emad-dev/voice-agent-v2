"""Score a run file (from run.py) against a labelled set: the core retrieval metrics.

    uv run python -m evals.retrieval.score --set evals/retrieval/dev.jsonl --run RUN.jsonl

Answerable queries: hit, recall and precision at k, MRR and graded NDCG at k (relevant =
grade >= 2). No-answer queries: precision and recall of abstaining, and the false abstain
rate on answerable ones. Latency p50/p95 over the run's totals. A product id stands for its
variants; ranks are counted after duplicates are removed. Each metric is printed on its own.
"""

import argparse
import json
from pathlib import Path
from typing import Any

from evals.retrieval import metrics as m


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
