"""Retrieval profiles file and startup wiring."""

import asyncio

import pytest

from vagent.bootstrap import (
    build_retrieval,
    load_catalogs,
    load_policies,
    load_retrieval_profiles,
    load_sites,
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
