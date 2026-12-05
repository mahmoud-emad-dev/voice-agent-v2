"""Retrieval profiles file and startup wiring."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

import pytest

from vagent.application.ports import (
    EmbeddingInfo,
    Embeddings,
    EmbedTask,
    ModelError,
    ModelErrorKind,
)
from vagent.bootstrap import (
    Retrieval,
    build_retrieval,
    load_catalogs,
    load_policies,
    load_retrieval_profiles,
    load_sites,
    load_vocabularies,
)
from vagent.config import RetrievalSettings

SITES = load_sites()
PROFILES = load_retrieval_profiles()


def test_profiles_file_is_valid_and_holds_the_frozen_candidates() -> None:
    assert {"products-lexical", "products-hybrid", "policies-lexical"} <= set(PROFILES)
    hybrid = PROFILES["products-hybrid"]
    assert hybrid.dense.enabled and hybrid.fusion.method == "dbsf"
    assert all(p.filter_extraction == "tool_args" for p in PROFILES.values() if p.unit == "product")


def test_startup_builds_each_sites_retrievers_from_the_settings() -> None:
    catalogs = load_catalogs(SITES)
    retrieval = asyncio.run(build_retrieval(RetrievalSettings(), catalogs, load_policies(SITES)))
    site = retrieval.sites["demo-electronics"]
    assert site.products.profile.label == "products-lexical@v1"
    assert site.policies is not None and site.policies.profile.unit == "policy"
    with pytest.raises(ValueError, match="no product retrieval profile"):
        asyncio.run(
            build_retrieval(RetrievalSettings(products_profile="policies-lexical"), catalogs, {})
        )


class Recorder:
    """Stands in for the provider client; remembers its timeout and every embed call."""

    made: ClassVar[list[Recorder]] = []

    def __init__(self, model: str, dims: int, *, timeout_s: float, **_: object) -> None:
        self.info = EmbeddingInfo("gemini", model.partition("/")[2], dims)
        self.timeout_s = timeout_s
        self.calls = 0
        self.closed = False
        Recorder.made.append(self)

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        self.calls += 1
        return Embeddings([[1.0] + [0.0] * (self.info.dims - 1) for _ in texts], None)

    async def aclose(self) -> None:
        self.closed = True


def test_the_index_build_has_its_own_timeout_and_a_second_start_embeds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("vagent.bootstrap.make_embedder", Recorder)
    settings = RetrievalSettings(
        products_profile="products-hybrid",
        embedding_api_key="k",
        vector_dir=tmp_path,
        embedding_build_texts_per_minute=0,  # no pacing: this test is about timeouts and cache
    )
    catalogs, policies = load_catalogs(SITES), load_policies(SITES)
    asyncio.run(build_retrieval(settings, catalogs, policies))
    query, build = Recorder.made
    assert (query.timeout_s, build.timeout_s) == (1.5, 30)  # live queries stay short
    assert build.calls > 0 and build.closed and query.calls == 0
    Recorder.made.clear()
    asyncio.run(build_retrieval(settings, catalogs, policies))
    assert sum(r.calls for r in Recorder.made) == 0  # cache first: the restart sends nothing


@pytest.mark.parametrize(("kind", "starts"), [("unavailable", True), ("rejected", False)])
def test_an_embedding_outage_at_startup_leaves_lexical_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: ModelErrorKind, starts: bool
) -> None:
    class Down(Recorder):
        async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
            raise ModelError(kind, "down")

    monkeypatch.setattr("vagent.bootstrap.make_embedder", Down)
    settings = RetrievalSettings(
        products_profile="products-hybrid",
        embedding_api_key="k",
        vector_dir=tmp_path,
        embedding_build_retry_budget_s=0,
    )

    def build() -> Retrieval:
        return asyncio.run(build_retrieval(settings, load_catalogs(SITES), load_policies(SITES)))

    if not starts:  # a refused key is a configuration error, not an outage
        with pytest.raises(ModelError):
            build()
        return
    found = asyncio.run(build().sites["demo-electronics"].products.retrieve("Sony WH-1000XM5"))
    assert found.hits and found.trace.degraded == "dense_unavailable"


def test_a_commerce_site_reads_the_policy_book_in_its_data_folder() -> None:
    shop = SITES["demo-electronics"].model_copy(update={"catalog": None, "data": "nabd-store"})

    book = load_policies({"shop": shop})["shop"]

    assert {"returns", "shipping", "warranty"} <= {p.id for p in book.policies}


def test_a_commerce_sites_vocabulary_is_read_and_a_missing_folder_stops_startup() -> None:
    shop = SITES["demo-electronics"].model_copy(update={"catalog": None, "data": "nabd-store"})

    words = load_vocabularies({"shop": shop})["shop"]

    assert "سامسونج" in words.brands["samsung"].aliases
    assert words.categories["smartphones"].ar
    with pytest.raises(ValueError, match="no data folder nowhere"):
        load_vocabularies({"shop": shop.model_copy(update={"data": "nowhere"})})
