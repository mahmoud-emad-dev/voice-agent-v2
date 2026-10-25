"""The dense leg: unit vectors per retrieval unit and exact cosine search, in process.

For a catalog of a few thousand short products exact search is a matrix-vector product
(5k x 1024 floats = 20 MB, well under a millisecond), so no approximate index or vector
service is needed to measure embedding quality. A vector database can replace this class
behind the same two calls (build, search) when scale or filtering earns it.

Document vectors are computed once per (embedding model, dims, template, catalog version)
and stored as a file next to a small JSON header; any change to one of those four makes a
new file, so stale vectors are never mixed with new ones. Query vectors are computed per
query: that call is the dense leg's real latency and cost.
"""

import hashlib
import json
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from vagent.application.ports import EmbeddingPort
from vagent.application.retrieval.documents import SearchDoc
from vagent.application.retrieval.lexical import Scored


@dataclass(frozen=True)
class IndexBuild:
    """How the vectors were obtained, for the resource report."""

    cached: bool
    seconds: float
    tokens: int | None
    bytes: int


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


def _texts_hash(docs: Sequence[SearchDoc]) -> str:
    digest = hashlib.sha256()
    for doc in docs:
        digest.update(f"{doc.id}\x00{doc.text}\x01".encode())
    return digest.hexdigest()[:16]


def _load(cache_dir: Path, name: str, ids: list[str], key: str) -> np.ndarray | None:
    if not (cache_dir / f"{name}.npy").exists():
        return None
    header = json.loads((cache_dir / f"{name}.json").read_text(encoding="utf-8"))
    if header["ids"] != ids or header["model"] != key:
        return None
    matrix: np.ndarray = np.load(cache_dir / f"{name}.npy")
    return matrix


def _store(cache_dir: Path, name: str, matrix: np.ndarray, header: dict[str, object]) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    np.save(cache_dir / f"{name}.npy", matrix)
    (cache_dir / f"{name}.json").write_text(json.dumps(header), encoding="utf-8")


async def build_index(
    docs: Sequence[SearchDoc], embedder: EmbeddingPort, cache_dir: Path | None
) -> tuple[VectorIndex, IndexBuild]:
    """Vectors for `docs`, read from the cache when this exact space and text were embedded
    before, otherwise embedded now (and stored when `cache_dir` is given). Runs at startup:
    the small file reads and writes block briefly, before any visitor is served."""
    key = embedder.info.key
    name = f"{key.replace('/', '_').replace('@', '-')}-{_texts_hash(docs)}"
    ids = [d.id for d in docs]
    started = time.perf_counter()
    cached = _load(cache_dir, name, ids, key) if cache_dir is not None else None
    if cached is not None:
        index = VectorIndex(ids, cached, key)
        return index, IndexBuild(True, time.perf_counter() - started, None, index.nbytes)
    result = await embedder.embed([d.text for d in docs], "document")
    matrix = np.asarray(result.vectors, dtype=np.float32)
    index = VectorIndex(ids, matrix, key)
    if cache_dir is not None:
        header = {"model": key, "ids": ids, "dims": index.dims, "tokens": result.tokens}
        _store(cache_dir, name, matrix, header)
    took = time.perf_counter() - started
    return index, IndexBuild(False, took, result.tokens, index.nbytes)
