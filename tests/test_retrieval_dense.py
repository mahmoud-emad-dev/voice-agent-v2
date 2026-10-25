import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import httpx2
import numpy as np
import pytest

from vagent.adapters.outbound.embeddings import make_embedder
from vagent.application.ports import EmbeddingInfo, Embeddings, EmbedTask, ModelError
from vagent.application.retrieval.dense import VectorIndex, build_index
from vagent.application.retrieval.documents import SearchDoc
from vagent.application.retrieval.fusion import dbsf, rrf
from vagent.application.retrieval.lexical import Scored


def s(*pairs: tuple[str, float]) -> list[Scored]:
    return [Scored(i, v) for i, v in pairs]


def test_rrf_uses_ranks_only_and_rewards_agreement() -> None:
    lexical = s(("A", 12.8), ("C", 9.0), ("B", 1.0))
    dense = s(("B", 0.83), ("A", 0.81), ("E", 0.5))
    fused = rrf([(lexical, 1.0), (dense, 1.0)], k=2)
    assert [h.id for h in fused][:2] == ["A", "B"]  # high in both lists
    assert fused[0].score == pytest.approx(1 / 2 + 1 / 3)  # Qdrant: 1/(k + rank), rank from 0
    # Scaling one leg's scores changes nothing: only ranks count.
    louder = [Scored(h.id, h.score * 100) for h in lexical]
    assert rrf([(louder, 1.0), (dense, 1.0)], k=2) == fused
    # A weight w turns rank r into (r + 1) / w - 1: a heavier dense leg lifts its own items.
    weighted = {h.id: h.score for h in rrf([(lexical, 1.0), (dense, 2.0)], k=2)}
    assert weighted["B"] == pytest.approx(1 / (2 + 3 - 1) + 1 / (2 + 0.5 - 1))
    assert weighted["E"] > weighted["C"]  # dense-only E now beats lexical-only C


def test_dbsf_normalizes_each_leg_and_applies_weights() -> None:
    lexical = s(("A", 30.0), ("B", 3.0), ("C", 2.0))
    dense = s(("C", 0.9), ("B", 0.89), ("A", 0.88))
    assert [h.id for h in dbsf([(lexical, 1.0), (dense, 0.0)])] == ["A", "B", "C"]
    assert dbsf([(lexical, 0.0), (dense, 1.0)])[0].id == "C"
    fused = dbsf([(lexical, 1.0), (dense, 1.0)])
    # Mean +/- 3 sample sd spans 0..1, so with few candidates each leg adds 0..1 (unclipped).
    assert all(0 <= h.score <= 2 for h in fused)
    assert dbsf([(s(("X", 0.4)), 1.0)])[0].score == 0.5  # one candidate: no spread


class FakeEmbedder:
    def __init__(self) -> None:
        self.info = EmbeddingInfo("fake", "m", 2)
        self.calls = 0

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        self.calls += 1
        return Embeddings([[1.0, 0.0] if "a" in t else [0.0, 1.0] for t in texts], 3)

    async def aclose(self) -> None:
        pass


DOCS = [
    SearchDoc("P1", "product", "alpha", "P1", "s", None, "v"),
    SearchDoc("P2", "product", "bob", "P2", "s", None, "v"),
]


def test_exact_index_ranks_by_cosine_and_respects_allowed() -> None:
    index = VectorIndex(["P1", "P2"], np.array([[1, 0], [0.6, 0.8]]), "fake/m@2")
    assert [h.id for h in index.search([1.0, 0.0], 5)] == ["P1", "P2"]
    assert [h.id for h in index.search([1.0, 0.0], 5, {"P2"})] == ["P2"]


def test_document_vectors_are_cached_per_space_and_text(tmp_path: Path) -> None:
    embedder = FakeEmbedder()
    _, first = asyncio.run(build_index(DOCS, embedder, tmp_path))
    _, again = asyncio.run(build_index(DOCS, embedder, tmp_path))
    assert not first.cached and again.cached and embedder.calls == 1
    changed = [DOCS[0], SearchDoc("P2", "product", "bobby", "P2", "s", None, "v")]
    _, rebuilt = asyncio.run(build_index(changed, embedder, tmp_path))
    assert not rebuilt.cached  # new text, new vectors


def test_gemini_adapter_sends_prefixes_and_dimensions() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        n = len(body["requests"])
        return httpx2.Response(
            200,
            json={
                "embeddings": [{"values": [3.0, 4.0]} for _ in range(n)],
                "usageMetadata": {"promptTokenCount": 7},
            },
        )

    embedder = make_embedder(
        "gemini/gemini-embedding-2", 2, base_url="https://x/v1beta", api_key="k", timeout_s=5
    )
    embedder._client._transport = httpx2.MockTransport(handler)
    result = asyncio.run(embedder.embed(["hi"], "query"))
    request = seen[0]["requests"][0]  # type: ignore[index]
    assert request["content"]["parts"][0]["text"].startswith("task: search result | query: ")
    assert request["outputDimensionality"] == 2
    assert result.vectors == [[0.6, 0.8]] and result.tokens == 7  # unit length


def test_openai_compatible_adapter_reports_errors_and_cost() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if body["model"] == "bad":
            return httpx2.Response(429, text="slow down")
        assert body["input_type"] == "document" and body["dimensions"] == 2
        data = [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(body["input"]))]
        return httpx2.Response(
            200, json={"data": data, "usage": {"prompt_tokens": 4, "cost": 0.00001}}
        )

    good = make_embedder(
        "openrouter/mongodb/voyage-4-lite", 2, base_url="https://x", api_key="k", timeout_s=5
    )
    good._client._transport = httpx2.MockTransport(handler)
    result = asyncio.run(good.embed(["a", "b"], "document"))
    assert len(result.vectors) == 2 and good.cost_usd == pytest.approx(0.00001)  # type: ignore[union-attr]
    bad = make_embedder("local/bad", 2, base_url="https://x", api_key=None, timeout_s=5)
    bad._client._transport = httpx2.MockTransport(handler)
    with pytest.raises(ModelError) as error:
        asyncio.run(bad.embed(["a"], "query"))
    assert error.value.kind == "rate_limited"


def test_a_rate_limit_carries_the_providers_retry_delay() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = {"error": {"code": 429, "details": [{"retryDelay": "23s"}]}}
        return httpx2.Response(429, json=body)

    embedder = make_embedder(
        "gemini/gemini-embedding-2", 2, base_url="https://x/v1beta", api_key="k", timeout_s=5
    )
    embedder._client._transport = httpx2.MockTransport(handler)
    with pytest.raises(ModelError) as caught:
        asyncio.run(embedder.embed(["q"], "query"))
    assert caught.value.kind == "rate_limited" and caught.value.retry_after_s == 23.0
