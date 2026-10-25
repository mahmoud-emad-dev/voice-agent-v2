"""Fusion of the lexical and dense candidate lists (ladder stage D).

BM25 scores and cosine similarities are not on one scale, so they are never added raw.

Both follow Qdrant's documented formulas (hybrid queries, v1.20), so a k or a weight chosen
on the dev set here means the same thing if the index later moves into Qdrant:

- RRF uses ranks only: score(d) = sum over legs of 1 / (k + (rank + 1) / w - 1), rank from 0;
  with w = 1 that is 1 / (k + rank). Qdrant's default k is 2. A unit high in both lists wins;
  a unit only one leg found still counts.
- DBSF normalizes each leg's scores by its own distribution: (s - (mean - 3 sd)) / (6 sd),
  sample standard deviation, not clipped, then sums them. It keeps how much better the first
  result was than the rest, which RRF throws away. Qdrant's DBSF has no weights; ours multiply
  each leg (1.0 = Qdrant's behaviour).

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
        if weight <= 0:
            continue
        for rank, hit in enumerate(ranked):
            scores[hit.id] = scores.get(hit.id, 0.0) + 1 / (k + (rank + 1) / weight - 1)
    return _ordered(scores, legs)


def dbsf(legs: Sequence[tuple[Sequence[Scored], float]]) -> list[Scored]:
    scores: dict[str, float] = {}
    for ranked, weight in legs:
        if not ranked:
            continue
        values = [h.score for h in ranked]
        mean = statistics.fmean(values)
        sd = statistics.stdev(values) if len(values) > 1 else 0.0
        for hit in ranked:
            norm = 0.5 if sd == 0 else (hit.score - (mean - 3 * sd)) / (6 * sd)
            scores[hit.id] = scores.get(hit.id, 0.0) + weight * norm
    return _ordered(scores, legs)


def _ordered(
    scores: dict[str, float], legs: Sequence[tuple[Sequence[Scored], float]]
) -> list[Scored]:
    # Ties: the earlier leg's order (lexical first), so results are deterministic.
    first_seen = {h.id: i for ranked, _ in reversed(legs) for i, h in enumerate(ranked)}
    order = sorted(scores, key=lambda d: (-scores[d], first_seen[d], d))
    return [Scored(d, scores[d]) for d in order]
