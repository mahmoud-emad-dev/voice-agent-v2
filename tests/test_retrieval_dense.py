import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import httpx2
import numpy as np
import pytest
from structlog.testing import capture_logs

from vagent.adapters.outbound.embeddings import make_embedder
from vagent.application.ports import EmbeddingInfo, Embeddings, EmbedTask, ModelError
from vagent.application.retrieval.dense import BuildPacing, VectorIndex, build_index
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


# ---- startup build against a rate-limited provider (the first staging deploy's failure) ----


class Clock:
    """Fake time: sleeping moves it forward, nothing really waits."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class LimitedEmbedder:
    """A free-tier provider: each call is logged with its time; scripted calls fail."""

    def __init__(self, clock: Clock, failures: dict[int, ModelError] | None = None) -> None:
        self.info = EmbeddingInfo("gemini", "m", 2)
        self.clock = clock
        self.failures = failures or {}
        self.sent: list[tuple[float, int]] = []  # (time, texts)

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        self.sent.append((self.clock(), len(texts)))
        if error := self.failures.get(len(self.sent)):
            raise error
        return Embeddings([[1.0, 0.0] for _ in texts], len(texts))

    async def aclose(self) -> None:
        pass


UNITS = [SearchDoc(f"P{i}", "product", f"unit {i}", f"P{i}", "s", None, "v") for i in range(250)]
RATE_LIMITED = ModelError("rate_limited", "quota", status=429, retry_after_s=20)
SLOW = ModelError("timeout", "ReadTimeout")


def pacing(clock: Clock, budget: float = 300) -> BuildPacing:
    return BuildPacing(texts_per_minute=90, retry_budget_s=budget, clock=clock, sleep=clock.sleep)


def test_a_build_is_paced_and_waits_out_a_rate_limit(tmp_path: Path) -> None:
    clock = Clock()
    embedder = LimitedEmbedder(clock, failures={2: RATE_LIMITED})
    index, build = asyncio.run(build_index(UNITS, embedder, tmp_path, pacing(clock)))
    assert index.dims == 2 and build.embedded == 250 and build.calls == 4
    # 90 texts a minute: batches a minute apart. The refused batch counts as sent, so its
    # retry (after at least the provider's 20 s) takes the next free minute.
    assert embedder.sent == [(0.0, 90), (60.0, 90), (120.0, 90), (180.0, 70)]
    for t, _ in embedder.sent:  # never more than 90 texts in any 60 s window
        assert sum(n for s, n in embedder.sent if t <= s < t + 60) <= 90


def test_a_failed_build_keeps_its_batches_and_a_restart_resumes(tmp_path: Path) -> None:
    clock = Clock()
    slow = LimitedEmbedder(clock, failures={2: SLOW})
    with pytest.raises(ModelError):
        asyncio.run(build_index(UNITS, slow, tmp_path, pacing(clock, budget=0)))
    assert slow.sent == [(0.0, 90), (60.0, 90)]  # it stopped at the failure: no hammering
    resumed = LimitedEmbedder(clock)
    _, build = asyncio.run(build_index(UNITS, resumed, tmp_path, pacing(clock)))
    assert build.embedded == 160 and [n for _, n in resumed.sent] == [90, 70]
    again = LimitedEmbedder(clock)
    _, cached = asyncio.run(build_index(UNITS, again, tmp_path, pacing(clock)))
    assert cached.cached and cached.calls == 0 and again.sent == []


def test_a_provider_that_keeps_refusing_ends_the_build_within_its_budget(tmp_path: Path) -> None:
    clock = Clock()
    embedder = LimitedEmbedder(clock, failures={n: RATE_LIMITED for n in range(1, 50)})
    with pytest.raises(ModelError, match="rate_limited"):
        asyncio.run(build_index(UNITS, embedder, tmp_path, pacing(clock, budget=60)))
    assert len(embedder.sent) == 4  # first try + three 20 s waits; then the startup fails


def test_a_daily_quota_stops_the_build_at_once_and_says_how_long(tmp_path: Path) -> None:
    clock = Clock()
    daily = ModelError("rate_limited", "quota", status=429, retry_after_s=58062)
    embedder = LimitedEmbedder(clock, failures={1: daily})
    with capture_logs() as logs, pytest.raises(ModelError):
        asyncio.run(build_index(UNITS, embedder, tmp_path, pacing(clock)))
    assert len(embedder.sent) == 1 and clock.sleeps == []
    stopped = [e for e in logs if e["event"] == "embedding build stopped"]
    assert stopped and stopped[0]["asked_wait_s"] == 58062


def test_builds_of_one_startup_share_the_pace(tmp_path: Path) -> None:
    clock = Clock()
    embedder, shared = LimitedEmbedder(clock), pacing(clock)
    asyncio.run(build_index(UNITS[:150], embedder, tmp_path, shared))  # products
    policies = [
        SearchDoc(f"F{i}", "policy_section", f"rule {i}", f"F{i}", "s", None, "v")
        for i in range(45)
    ]
    asyncio.run(build_index(policies, embedder, tmp_path, shared))
    # The policy batch waits for the products' last slot instead of starting at once.
    assert embedder.sent == [(0.0, 90), (60.0, 60), (100.0, 45)]


def test_only_changed_units_are_embedded_again(tmp_path: Path) -> None:
    clock = Clock()
    asyncio.run(build_index(UNITS[:10], LimitedEmbedder(clock), tmp_path))
    edited = [*UNITS[:9], SearchDoc("P9", "product", "unit nine", "P9", "s", None, "v")]
    embedder = LimitedEmbedder(clock)
    _, build = asyncio.run(build_index(edited, embedder, tmp_path))
    assert build.embedded == 1 and embedder.sent == [(clock(), 1)]
