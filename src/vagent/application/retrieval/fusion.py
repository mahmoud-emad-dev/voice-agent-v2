"""Fusion of the lexical and dense candidate lists (ladder stage D).

BM25 scores and cosine similarities are not on one scale, so they are never added raw.

- RRF uses ranks only: score(d) = sum over legs of w / (k + rank(d)), rank from 1. A unit high
  in both lists wins; a unit only one leg found still counts.
- DBSF normalizes each leg's scores by its own distribution, mapping mean -/+ 3 standard
  deviations to 0..1 (clipped), then sums them with the weights. It keeps how much better the
  first result was than the rest, which RRF throws away.

Neither wins in general; the dev set decides per catalog. Both are given exactly the same
candidate lists.
"""

import statistics
from collections.abc import Sequence

from vagent.application.retrieval.lexical import Scored


def rrf(legs: Sequence[tuple[Sequence[Scored], float]], k: float) -> list[Scored]:
    """Legs as (ranked candidates, weight)."""
    scores: dict[str, float] = {}
    for ranked, weight in legs:
        for rank, hit in enumerate(ranked, 1):
            scores[hit.id] = scores.get(hit.id, 0.0) + weight / (k + rank)
    return _ordered(scores, legs)


def dbsf(legs: Sequence[tuple[Sequence[Scored], float]]) -> list[Scored]:
    scores: dict[str, float] = {}
    for ranked, weight in legs:
        if not ranked:
            continue
        values = [h.score for h in ranked]
        mean = statistics.fmean(values)
        spread = 3 * statistics.pstdev(values)
        low, high = mean - spread, mean + spread
        for hit in ranked:
            norm = 0.5 if high == low else (hit.score - low) / (high - low)
            scores[hit.id] = scores.get(hit.id, 0.0) + weight * min(1.0, max(0.0, norm))
    return _ordered(scores, legs)


def _ordered(
    scores: dict[str, float], legs: Sequence[tuple[Sequence[Scored], float]]
) -> list[Scored]:
    # Ties: the earlier leg's order (lexical first), so results are deterministic.
    first_seen = {h.id: i for ranked, _ in reversed(legs) for i, h in enumerate(ranked)}
    order = sorted(scores, key=lambda d: (-scores[d], first_seen[d], d))
    return [Scored(d, scores[d]) for d in order]
