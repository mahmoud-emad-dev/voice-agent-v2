"""BM25 (Okapi) over retrieval units: the lexical baseline.

BM25 is a ranking formula, not a model. For each query term t in document d:

    idf(t) * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len(d) / avg_len))
    idf(t) = ln(1 + (N - df + 0.5) / (df + 0.5))        (the Lucene form: never negative)

k1 bounds how much repeating a word helps; b how much long documents are penalized. Defaults
are Lucene's (k1 = 1.2, b = 0.75). The index is built in memory at startup: for a catalog of
a few thousand short products that takes milliseconds and needs no service.
"""

import math
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from vagent.application.retrieval.documents import SearchDoc
from vagent.application.retrieval.text import NormalizationProfile, tokens


@dataclass(frozen=True)
class Scored:
    id: str
    score: float


class BM25Index:
    def __init__(
        self,
        docs: Sequence[SearchDoc],
        normalization: NormalizationProfile,
        *,
        k1: float = 1.2,
        b: float = 0.75,
    ) -> None:
        self.normalization = normalization
        self.k1, self.b = k1, b
        self._ids = [d.id for d in docs]
        self._tf = [Counter(tokens(d.text, normalization)) for d in docs]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = sum(self._len) / len(docs) if docs else 0.0
        df: Counter[str] = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        n = len(docs)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self._unseen = math.log(1 + (n + 0.5) / 0.5)

    def __len__(self) -> int:
        return len(self._ids)

    def known(self, term: str) -> bool:
        return term in self._idf

    def weight(self, term: str) -> float:
        """How telling a word is here (its idf); one no unit holds counts the most."""
        return self._idf.get(term, self._unseen)

    def search(
        self, query: str, depth: int, allowed: Collection[str] | None = None
    ) -> list[Scored]:
        """The `depth` best units with a positive score, best first (ties: index order)."""
        terms = set(tokens(query, self.normalization)) & self._idf.keys()
        if not terms:
            return []
        k1, b = self.k1, self.b
        hits = []
        for i, tf in enumerate(self._tf):
            if allowed is not None and self._ids[i] not in allowed:
                continue
            norm = k1 * (1 - b + b * self._len[i] / self._avg)
            score = sum(self._idf[t] * tf[t] * (k1 + 1) / (tf[t] + norm) for t in terms if t in tf)
            if score > 0:
                hits.append((score, -i))
        hits.sort(reverse=True)
        return [Scored(self._ids[-neg], score) for score, neg in hits[:depth]]

    def count_all(self, query: str, allowed: Collection[str] | None = None) -> int:
        """How many units hold every word of the query (`search` ranks those with any)."""
        terms = set(tokens(query, self.normalization))
        return sum(
            terms <= tf.keys()
            for unit, tf in zip(self._ids, self._tf, strict=True)
            if allowed is None or unit in allowed
        )
