"""Deterministic retrieval metrics over graded labels. Plain Python, no dependencies.

Conventions:
- `ranked` is the system's ordered list of unit ids (best first); duplicates after the first
  are ignored.
- `labels` maps unit id -> grade (3 ideal, 2 relevant, 1 acceptable). Missing = 0.
- Binary metrics (recall, precision, hit, MRR) count an item as relevant when grade >=
  `min_grade` (default 2: "acceptable/supporting" items do not count as finding the answer).
  NDCG uses every grade.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence


def dedupe(ranked: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(ranked))


def relevant(labels: Mapping[str, int], min_grade: int = 2) -> set[str]:
    return {u for u, g in labels.items() if g >= min_grade}


def recall_at(
    ranked: Sequence[str], labels: Mapping[str, int], k: int, min_grade: int = 2
) -> float:
    """Share of the relevant items found in the top k (below 1 when more are relevant than k)."""
    rel = relevant(labels, min_grade)
    return len(rel & set(ranked[:k])) / len(rel) if rel else 0.0


def capped_recall_at(
    ranked: Sequence[str], labels: Mapping[str, int], k: int, min_grade: int = 2
) -> float:
    """Hits in the top k divided by min(k, #relevant): 1.0 means the top k held no more."""
    rel = relevant(labels, min_grade)
    return len(rel & set(ranked[:k])) / min(k, len(rel)) if rel else 0.0


def precision_at(
    ranked: Sequence[str], labels: Mapping[str, int], k: int, min_grade: int = 2
) -> float:
    """Relevant items in the top k divided by k (an empty slot counts as not relevant)."""
    rel = relevant(labels, min_grade)
    return len(rel & set(ranked[:k])) / k


def hit_at(ranked: Sequence[str], labels: Mapping[str, int], k: int, min_grade: int = 2) -> float:
    rel = relevant(labels, min_grade)
    return 1.0 if rel & set(ranked[:k]) else 0.0


def reciprocal_rank(
    ranked: Sequence[str], labels: Mapping[str, int], k: int | None = None, min_grade: int = 2
) -> float:
    """1 / rank of the first relevant item (rank counted from 1); 0 if none within k."""
    rel = relevant(labels, min_grade)
    for i, u in enumerate(ranked[:k] if k else ranked, 1):
        if u in rel:
            return 1.0 / i
    return 0.0


def ndcg_at(ranked: Sequence[str], labels: Mapping[str, int], k: int) -> float:
    """Graded NDCG: gain 2^grade - 1, discount log2(rank + 1); the ideal order uses all labels."""

    def dcg(grades: Sequence[int]) -> float:
        return sum(float(2**g - 1) / math.log2(i + 2) for i, g in enumerate(grades))

    ideal = dcg(sorted(labels.values(), reverse=True)[:k])
    return dcg([labels.get(u, 0) for u in ranked[:k]]) / ideal if ideal else 0.0


def first_relevant_rank(
    ranked: Sequence[str], labels: Mapping[str, int], min_grade: int = 2
) -> int | None:
    rel = relevant(labels, min_grade)
    return next((i for i, u in enumerate(ranked, 1) if u in rel), None)


def no_answer_scores(pairs: Sequence[tuple[bool, bool]]) -> dict[str, float | int]:
    """pairs = (truly no-answer, system abstained). Positive class = 'no answer'."""
    tp = sum(1 for t, a in pairs if t and a)
    fp = sum(1 for t, a in pairs if not t and a)
    fn = sum(1 for t, a in pairs if t and not a)
    n_ans = sum(1 for t, _ in pairs if not t)
    return {
        "no_answer_precision": tp / (tp + fp) if tp + fp else 0.0,
        "no_answer_recall": tp / (tp + fn) if tp + fn else 0.0,
        "false_abstain_rate": fp / n_ans if n_ans else 0.0,
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile (p in 0..100)."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]
