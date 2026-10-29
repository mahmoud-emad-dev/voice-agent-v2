"""The dense leg: unit vectors per retrieval unit and exact cosine search, in process.

For a catalog of a few thousand short products exact search is a matrix-vector product
(5k x 1024 floats = 20 MB, well under a millisecond), so no approximate index or vector
service is needed to measure embedding quality. A vector database can replace this class
behind the same two calls (build, search) when scale or filtering earns it.

Document vectors are cached per embedding space (model and dims) by each unit's content
hash (id and templated text), so a unit is embedded once, a changed unit gets a new vector
and stale vectors are never used. A startup build embeds only the units the cache lacks.
Query vectors are computed per query: that call is the dense leg's real latency and cost.
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import structlog

from vagent.application.ports import EmbeddingPort, ModelError
from vagent.application.retrieval.documents import SearchDoc
from vagent.application.retrieval.lexical import Scored

logger = structlog.stdlib.get_logger("vagent.retrieval")


@dataclass(frozen=True)
class IndexBuild:
    """How the vectors were obtained, for the resource report."""

    cached: bool  # every unit came from the cache (no embedding call)
    seconds: float
    tokens: int | None
    bytes: int
    embedded: int = 0  # units embedded by this build
    calls: int = 0  # embedding requests sent, retries included


@dataclass
class BuildPacing:
    """How startup builds treat a rate-limited embedding API. One instance is shared by every
    build of a startup (products, policies, each site): the provider's quota is per key and
    model, not per index.

    Batches start no faster than `texts_per_minute` (free tiers count every text of a batch
    as one request). A rate limit or timeout is retried after the provider's own delay (or
    `retry_wait_s`) while a build's total wait stays within `retry_budget_s`; past it the
    build fails. Clock and sleep are injectable so tests run on a fake clock.
    """

    texts_per_minute: int | None = None
    retry_budget_s: float = 0.0
    retry_wait_s: float = 30.0
    batch: int = 100
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    next_start: float = float("-inf")  # the earliest time the next batch may go


class VectorIndex:
    def __init__(self, ids: Sequence[str], vectors: np.ndarray, model_key: str) -> None:
        if vectors.shape[0] != len(ids):
            raise ValueError("one vector per unit")
        self.model_key = model_key
        self._ids = list(ids)
        self._matrix = vectors.astype(np.float32)

    @property
    def dims(self) -> int:
        return int(self._matrix.shape[1])

    @property
    def nbytes(self) -> int:
        return int(self._matrix.nbytes)

    def search(
        self, query: Sequence[float], depth: int, allowed: Collection[str] | None = None
    ) -> list[Scored]:
        scores = self._matrix @ np.asarray(query, dtype=np.float32)
        order = np.argsort(-scores, kind="stable")
        hits = []
        for i in order:
            doc_id = self._ids[int(i)]
            if allowed is not None and doc_id not in allowed:
                continue
            hits.append(Scored(doc_id, float(scores[int(i)])))
            if len(hits) == depth:
                break
        return hits


def _unit_hash(doc: SearchDoc) -> str:
    return hashlib.sha256(f"{doc.id}\x00{doc.text}".encode()).hexdigest()[:24]


class _UnitCache:
    """Vectors of one embedding space by unit content hash, in one .npy file and a JSON
    header. Entries are only added: units of other sets (products, policies) and earlier
    catalog versions share the file, so a changed unit costs one new vector, not a rebuild.
    Saved after every batch (write, then rename), so a build that stops part way resumes."""

    def __init__(self, cache_dir: Path | None, key: str) -> None:
        self.vectors: dict[str, np.ndarray] = {}
        self._dir = cache_dir
        self._key = key
        name = key.replace("/", "_").replace("@", "-")
        self._npy = cache_dir / f"{name}.units.npy" if cache_dir else None
        self._json = cache_dir / f"{name}.units.json" if cache_dir else None
        if self._npy and self._json and self._npy.exists() and self._json.exists():
            header = json.loads(self._json.read_text(encoding="utf-8"))
            matrix = np.load(self._npy)
            hashes = header.get("hashes", [])
            # Rows are only appended, so the header's units are the matrix's first rows.
            if header.get("model") == key and len(hashes) <= matrix.shape[0]:
                self.vectors = dict(zip(hashes, matrix[: len(hashes)], strict=True))

    def save(self) -> None:
        if not (self._dir and self._npy and self._json):
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        hashes = list(self.vectors)
        matrix = np.stack([self.vectors[h] for h in hashes]).astype(np.float32)
        tmp_npy, tmp_json = self._npy.with_suffix(".tmp.npy"), self._json.with_suffix(".tmp")
        with tmp_npy.open("wb") as out:
            np.save(out, matrix)
        tmp_json.write_text(json.dumps({"model": self._key, "hashes": hashes}), encoding="utf-8")
        # The vectors land before the header that names them: a crash between the two
        # renames leaves the old header, which still names the matrix's first rows.
        tmp_npy.replace(self._npy)
        tmp_json.replace(self._json)


async def build_index(
    docs: Sequence[SearchDoc],
    embedder: EmbeddingPort,
    cache_dir: Path | None,
    pacing: BuildPacing | None = None,
) -> tuple[VectorIndex, IndexBuild]:
    """Vectors for `docs`: every unit found in the cache (same space, same text) is reused;
    only the others are embedded, in paced batches, and the cache is saved after each
    batch. Runs at startup, before any visitor is served."""
    pacing = pacing or BuildPacing()
    key = embedder.info.key
    started = time.perf_counter()
    cache = _UnitCache(cache_dir, key)
    hashes = [_unit_hash(d) for d in docs]
    missing = [i for i, h in enumerate(hashes) if h not in cache.vectors]
    size = min(pacing.batch, pacing.texts_per_minute or pacing.batch)
    tokens, calls, waited = 0, 0, 0.0
    for first in range(0, len(missing), size):
        batch = missing[first : first + size]
        while True:
            if (pause := pacing.next_start - pacing.clock()) > 0:
                await pacing.sleep(pause)
            if pacing.texts_per_minute:
                pacing.next_start = pacing.clock() + 60 * len(batch) / pacing.texts_per_minute
            calls += 1
            try:
                result = await embedder.embed([docs[i].text for i in batch], "document")
                break
            except ModelError as error:
                delay = error.retry_after_s or pacing.retry_wait_s
                retryable = error.kind in ("rate_limited", "timeout", "unavailable")
                if not retryable or waited + delay > pacing.retry_budget_s:
                    logger.error("embedding build stopped", model=key, error_kind=error.kind,
                                 asked_wait_s=error.retry_after_s, waited_s=waited,
                                 done=first, total=len(missing))  # fmt: skip
                    raise
                waited += delay
                logger.warning("embedding build retry", model=key, error_kind=error.kind,
                               wait_s=delay, done=first, total=len(missing))  # fmt: skip
                pacing.next_start = max(pacing.next_start, pacing.clock() + delay)
        for i, vector in zip(batch, result.vectors, strict=True):
            cache.vectors[hashes[i]] = np.asarray(vector, dtype=np.float32)
        cache.save()
        tokens += result.tokens or 0
        logger.info("embedding build progress", model=key,
                    done=first + len(batch), total=len(missing))  # fmt: skip
    rows = [cache.vectors[h] for h in hashes]
    matrix = np.stack(rows) if rows else np.zeros((0, embedder.info.dims), dtype=np.float32)
    index = VectorIndex([d.id for d in docs], matrix, key)
    took = time.perf_counter() - started
    return index, IndexBuild(
        not missing, took, tokens or None, index.nbytes, embedded=len(missing), calls=calls
    )
