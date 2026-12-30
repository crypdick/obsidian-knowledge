"""Matching chunks drive snippets, without exposing stale or untrusted file contents."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing

from lib.vault_index.config import VaultIndexConfig
from lib.vault_index.excerpts import Evidence
from lib.vault_index.index_state import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_TOKENS
from lib.vault_index.indexer import Indexer
from lib.vault_index.keyword import sqlite_fts_search
from lib.vault_index.models import Hit
from obsidian_knowledge_vendor.memweave.chunking.markdown import chunk_markdown
from obsidian_knowledge_vendor.memweave.search.strategy import RawSearchRow


def test_keyword_matches_return_multiple_live_ranges(tmp_path):
    note = tmp_path / "orchids.md"
    lines = [f"greenhouse {i} " + "x" * 700 for i in range(10)]
    note.write_text("\r\n".join(lines))
    instance = Indexer(tmp_path, tmp_path / "cache", VaultIndexConfig(), vector_enabled=False)
    try:
        instance.full_reindex()
        hit = instance.search("greenhouse")[0]
        assert 1 < len(hit.excerpts) <= 5
        assert hit.snippet == hit.excerpts[0].text
        for excerpt in hit.excerpts:
            assert excerpt.text.startswith("greenhouse")
            assert excerpt.text_score > 0 and excerpt.vector_score is None
            assert any(
                line.startswith(excerpt.text.removesuffix("..."))
                for line in lines[excerpt.start_line - 1 : excerpt.end_line]
            )
        note.write_text("Completely different file")
        hit = instance.search("greenhouse")[0]
        assert hit.snippet == "" and hit.excerpts == []
    finally:
        asyncio.run(instance._store.close())


def test_cross_section_signals_keep_distinct_scores_and_best_passages(tmp_path):
    note = tmp_path / "trip.md"
    lines = [f"orchid {i}" + "x" * 1000 for i in range(12)]
    text = "\n".join(lines)
    note.write_text(text)
    chunks = chunk_markdown(text, DEFAULT_CHUNK_TOKENS, DEFAULT_CHUNK_OVERLAP)

    def match(i, vector=None, keyword=None):
        return RawSearchRow(str(i), str(note), "memory", *chunks[i], 0.5, vector, keyword)

    evidence = Evidence()
    evidence.collect(
        [match(i, vector=0.8 + 0.01 * i) for i in range(10, 1, -1)],
        [match(0, keyword=0.9), match(10, keyword=0.8)],
    )
    hit = evidence.attach(tmp_path, [Hit(path=note.name, score=1)], "orchid")[0]
    assert len(hit.excerpts) == 5
    first, second = hit.excerpts[:2]
    assert first.text_score == 0.9 and first.vector_score is None
    assert second.vector_score == 0.9 and second.text_score == 0.8
    assert second.start_line == chunks[10].start_line
    assert second.end_line == chunks[10].end_line
    assert hit.snippet == first.text
    assert len({e.text for e in hit.excerpts}) == 5


def test_semantic_chunk_without_literal_match_is_not_the_title(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "travel.md"
    content = "# Travel\n" + "filler " * 200 + "\nTrains are cheaper after rush hour."
    note.write_text(content)
    chunk = chunk_markdown(content, DEFAULT_CHUNK_TOKENS, DEFAULT_CHUNK_OVERLAP)[-1]
    evidence = Evidence()
    evidence.collect([RawSearchRow("id", str(note), "memory", *chunk, 0.8, vector_score=0.8)], [])
    hit = Hit(path=note.name, score=80)
    preview = evidence.attach(vault, [hit], "fare")[0].snippet
    assert not preview.startswith("# Travel")
    assert "Trains are cheaper" in preview
    note.rename(tmp_path / "outside.md")
    note.symlink_to(tmp_path / "outside.md")
    assert evidence.attach(vault, [hit], "fare") == [hit]


def test_empty_matching_chunk_has_no_excerpt(tmp_path):
    note = tmp_path / "empty.md"
    note.write_text("   ")
    evidence = Evidence()
    evidence.record(str(note), 1, 1, "   ", text_score=0.5)
    hit = Hit(path=note.name, score=0)
    assert evidence.attach(tmp_path, [hit], "text") == [hit]


def test_keyword_budget_counts_eligible_notes_only(tmp_path):
    vault = tmp_path / "vault"
    cache = tmp_path / "cache"
    cache.mkdir()
    with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
        db.execute(
            "CREATE VIRTUAL TABLE chunks_fts USING fts5(text, path UNINDEXED, start_line UNINDEXED, end_line UNINDEXED)"
        )
        db.executemany(
            "INSERT INTO chunks_fts VALUES(?,?,1,1)",
            [
                ("match " * n, str(p))
                for n, p in enumerate([vault / "ok.md", vault / "hidden.md", tmp_path / "outside.md"], 1)
            ],
        )
    hits, full = sqlite_fts_search(
        vault, cache, "match", 1, lambda path: path != "hidden.md", evidence=Evidence()
    )
    assert [hit.path for hit in hits] == ["ok.md"]
    assert full
