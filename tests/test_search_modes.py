"""Verify signal selection and ranking explanations against real SQLite searches."""

from __future__ import annotations

import sqlite3
import struct
from contextlib import closing
from pathlib import Path

import pytest
import sqlite_vec

from lib.vault_index.config import VaultIndexConfig
from lib.vault_index.indexer import Indexer
from tests.test_vector_latency import seed_cache


@pytest.fixture
def ranked_index(tmp_path):
    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=240)
    with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.execute(
            "UPDATE chunks SET path = ?, text = ? WHERE id = '0'",
            (str(tmp_path / "orchid.md"), "orchid sunrise"),
        )
        db.execute("UPDATE chunks SET text = ? WHERE id = '1'", ("## Orchid sunrise",))
        db.execute("UPDATE chunks SET text = ? WHERE id = '2'", ("```sh\n# Orchid sunrise\n```",))
        for i, x in enumerate([0.8, 0.6], start=1):
            db.execute(
                "UPDATE chunks_vec SET embedding = ? WHERE id = ?",
                (struct.pack("<1024f", x, (1 - x * x) ** 0.5, *([0.0] * 1022)), str(i)),
            )
        db.execute(
            "INSERT INTO chunks_fts SELECT text, id, path, source, model, start_line, end_line FROM chunks"
        )
        for path, body in db.execute("SELECT path, text FROM chunks WHERE id IN ('0','1','2')"):
            Path(path).write_text(body)
    instance = Indexer(tmp_path, cache, VaultIndexConfig(heading_boost=1.5), skip_probe=True)

    async def embed_query(text):
        return [1.0, *([0.0] * 1023)]

    instance._store.embedding_provider.embed_query = embed_query
    return instance


def test_hybrid_boosts_title_and_heading_not_code(ranked_index):
    report = ranked_index.search_report("ORCHID sunrise", mode="hybrid", explain=True)
    assert report.mode == "hybrid"
    assert report.fusion == "rrf"
    assert report.hits[0].path == "note-1.md"
    assert [hit.heading_boost for hit in report.hits[:3]] == [1.5, 1.25, 1.0]
    first = report.hits[0]
    assert first.score == pytest.approx(
        round(1.5 * 50 * (61 / (60 + first.vector_rank) + 61 / (60 + first.text_rank)), 1)
    )
    stats = report.diagnostics
    assert stats.pool_size == 200 and stats.pool_saturated
    assert stats.candidates == {"vector": 200, "keyword": 3, "notes": 200}
    assert stats.accelerator == "exact"
    assert {
        "embedding",
        "vector",
        "keyword",
        "fusion",
        "filtering",
        "excerpts",
        "total",
    } <= stats.timings_ms.keys()
    assert all(0 <= t <= stats.timings_ms["total"] for t in stats.timings_ms.values())
    ranked_index.config.heading_boost = 1.0
    plain = ranked_index.search_report("ORCHID sunrise")
    assert plain.hits[0].path == "orchid.md"
    assert plain.diagnostics is None


def test_vector_does_not_query_fts_or_boost_headings(ranked_index):
    with closing(sqlite3.connect(ranked_index.cache_dir / "index.sqlite")) as db, db:
        db.execute("DROP TABLE chunks_fts")
    report = ranked_index.search_report("orchid sunrise", mode="vector", explain=True, top_k=3)
    assert report.mode == "vector"
    assert report.fusion is None
    assert report.degraded_reason is None
    assert [(h.path, h.score, h.vector_rank) for h in report.hits] == [
        ("orchid.md", 100, 1),
        ("note-1.md", 80, 2),
        ("note-2.md", 60, 3),
    ]
    assert all(h.text_score is None and h.heading_boost == 1.0 for h in report.hits)
    assert "keyword" not in report.diagnostics.timings_ms
    assert "keyword" not in report.diagnostics.candidates


def test_keyword_does_not_embed(ranked_index):
    async def forbidden(text):
        pytest.fail("forced keyword search must not call the embedder")

    ranked_index._store.embedding_provider.embed_query = forbidden
    report = ranked_index.search_report("orchid", mode="keyword", explain=True)
    assert report.mode == "keyword" and report.degraded_reason is None
    assert report.diagnostics.candidates == {"keyword": 3}
    assert not report.diagnostics.pool_saturated
    assert report.diagnostics.accelerator == "fts5"
    assert "embedding" not in report.diagnostics.timings_ms
    assert "vector" not in report.diagnostics.timings_ms
    assert ranked_index.search_report("indexed", mode="keyword", explain=True).diagnostics.pool_saturated


@pytest.mark.parametrize("mode", ["hybrid", "vector"])
def test_no_silent_fallback_when_mode_forced(ranked_index, mode):
    ranked_index.vector_issue = "stale"
    with pytest.raises(ValueError, match=f"{mode} search unavailable: vector index requires reindex"):
        ranked_index.search("orchid", mode=mode)
    assert ranked_index.search_report("orchid").mode == "keyword"
