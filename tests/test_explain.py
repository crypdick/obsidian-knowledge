"""Explanations distinguish missing signals from a zero score."""

import pytest

from lib.vault_index.cli import build_parser
from lib.vault_index.explain import explain_search
from lib.vault_index.models import Excerpt, Hit, SearchDiagnostics, SearchReport


def test_show_evidence():
    report = SearchReport(
        mode="hybrid",
        fusion="rrf",
        degraded_reason=None,
        diagnostics=SearchDiagnostics(
            timings_ms={"vector": 15.6, "total": 22.1},
            candidates={"keyword": 4, "vector": 200},
            pool_size=200,
            pool_saturated=True,
            accelerator="ann",
        ),
        hits=[
            Hit(
                path="wiki/a.md",
                score=118.8,
                vector_score=0.85,
                vector_rank=2,
                text_score=0,
                text_rank=1,
                weight_applied=1.2,
                heading_boost=1.1,
                excerpts=[
                    Excerpt(start_line=5, end_line=9, text="glasshouse", vector_score=0.85),
                    Excerpt(start_line=30, end_line=32, text="orchids", text_score=0),
                ],
            )
        ],
    )
    text = explain_search(report)
    for detail in (
        "Fusion: rrf",
        "Retrieval: ann",
        "vector=200",
        "pool=200",
        "Candidate limit reached",
        "Time (ms): vector=15.6",
        "118.8  wiki/a.md",
        "vector 0.85 (rank 2)",
        "keyword 0 (rank 1)",
        "heading x1.1",
        "path x1.2",
        "lines 5-9 · vector 0.85: glasshouse",
        "lines 30-32 · keyword 0: orchids",
    ):
        assert detail in text


def test_explain_empty_and_legacy_report():
    result = SearchReport(mode="keyword", degraded_reason="offline", hits=[])
    assert explain_search(result) == "Mode: keyword\nFallback: offline\n(no results)"
    result.diagnostics = SearchDiagnostics()
    result.hits = [
        Hit(path="b.md", score=0, snippet="legacy snippet"),
        Hit(path="a.md", score=1, excerpts=[Excerpt(start_line=1, end_line=1, text="fresh")]),
    ]
    assert "legacy snippet" in explain_search(result)
    assert "lines 1-1: fresh" in explain_search(result)


def test_similar_is_not_a_text_search():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["search", "a.md", "--similar", "--mode", "hybrid"])
