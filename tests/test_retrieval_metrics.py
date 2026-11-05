from typing import Any

import pytest

from evals.retrieval import metrics as m
from evals.retrieval.score import constraint_precision, score


def test_metrics_count_grades_ranks_and_duplicates() -> None:
    labels = {"A": 3, "B": 2, "C": 1}
    ranked = m.dedupe(["C", "B", "B", "X", "A"])
    assert ranked == ["C", "B", "X", "A"]
    assert m.reciprocal_rank(ranked, labels) == 0.5  # C (grade 1) is not "relevant"
    assert m.recall_at(ranked, labels, 2) == 0.5 and m.precision_at(ranked, labels, 2) == 0.5
    assert m.ndcg_at(["A", "B", "C"], labels, 3) == pytest.approx(1.0)
    assert m.ndcg_at(ranked, labels, 3) < 1.0


def test_score_separates_answerable_and_no_answer_queries() -> None:
    queries: list[dict[str, Any]] = [
        {"query_id": "q1", "no_answer": False, "relevance": {"A": 3}},
        {"query_id": "q2", "no_answer": True, "relevance": {}},
        {"query_id": "q3", "no_answer": False, "relevance": {"B": 2}},
    ]
    rows = {
        "q1": {"ranked": ["A"], "abstained": False, "latency_ms": {"total": 4.0}},
        "q2": {"ranked": [], "abstained": True, "latency_ms": {"total": 2.0}},
        "q3": {"ranked": [], "abstained": True, "latency_ms": {"total": 3.0}},  # wrong abstain
    }
    result = score(queries, rows, 5)
    assert result["hit@5"] == 0.5 and result["mrr"] == 0.5
    assert result["no_answer_precision"] == 0.5 and result["no_answer_recall"] == 1.0
    assert result["false_abstain_rate"] == 0.5


def test_constraint_precision_needs_price_and_storage_on_the_same_variant() -> None:
    # S22 Ultra: 256 GB at 2902, 512 GB at 3254. "512 GB under 3000" is not met by the
    # cheaper 256 GB variant; queries without stated filters are left out.
    queries: list[dict[str, Any]] = [
        {"query_id": "q1", "expected_filters": {"options": {"storage": "512"}, "price_max": 3000}},
        {"query_id": "q2", "expected_filters": {"options": {"storage": "512"}, "price_max": 3500}},
        {"query_id": "q3"},
    ]
    rows = {q: {"ranked": ["NB-PH-002"]} for q in ("q1", "q2", "q3")}
    result = constraint_precision(queries, rows, 5)
    assert result["constraint_queries"] == 2 and result["constraint_precision"] == 0.5
    assert result["constraint_violations"] == {"q1": {"NB-PH-002": ["price_max"]}}
