"""Hybrid retrieval stays bounded on a populated vector cache."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import struct
from contextlib import closing
from pathlib import Path

import aiosqlite
import pytest
import sqlite_vec

from lib.vault_index.config import VaultIndexConfig
from lib.vault_index.index_state import embedding_fingerprint
from lib.vault_index.indexer import Indexer
from obsidian_knowledge_vendor.memweave.storage.schema import ensure_schema


def seed_cache(cache: Path, vault: Path, count: int = 6000) -> None:
    cache.mkdir()
    (cache / "embedder-fingerprint.txt").write_text(embedding_fingerprint())
    database = cache / "index.sqlite"

    async def schema():
        async with aiosqlite.connect(database) as connection:
            await ensure_schema(connection)
            await connection.enable_load_extension(True)
            await connection.load_extension(sqlite_vec.loadable_path())
            await connection.execute(
                "CREATE VIRTUAL TABLE chunks_vec USING vec0(id TEXT PRIMARY KEY, embedding FLOAT[1024])"
            )

    asyncio.run(schema())
    # Legacy caches retain full JSON embeddings alongside chunks_vec. NULL here
    # hid a hundreds-of-megabytes eligibility scan in the deployed index.
    stored_embedding = json.dumps([math.nextafter(1 / math.sqrt(1024), 1.0)] * 1024)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.executemany(
            "INSERT INTO chunks VALUES (?, ?, ?, 1, 1, ?, ?, ?, ?, 0)",
            [
                (
                    str(i),
                    str(vault / f"note-{i}.md"),
                    "memory",
                    str(i),
                    "ollama/bge-m3",
                    "indexed text",
                    stored_embedding,
                )
                for i in range(count)
            ],
        )
        connection.executemany(
            "INSERT INTO files VALUES (?, 'memory', ?, 0, 0)",
            [(str(vault / f"note-{i}.md"), str(i)) for i in range(count)],
        )
        connection.executemany(
            "INSERT INTO chunks_vec (id, embedding) VALUES (?, ?)",
            [(str(i), struct.pack("1024f", 1.0 if i == 0 else -1.0, *([0.0] * 1023))) for i in range(count)],
        )


@pytest.mark.parametrize("source_filter", [None, "memory", "sessions"])
def test_existing_cache_schema_adds_covering_eligibility_index_without_rebuild(tmp_path, source_filter):
    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=10)
    database = cache / "index.sqlite"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DROP INDEX IF EXISTS idx_chunks_model_source_id")

    async def reopen():
        async with aiosqlite.connect(database) as connection:
            await ensure_schema(connection)
            await ensure_schema(connection)
            async with connection.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM chunks WHERE model = ? AND (? IS NULL OR source = ?)",
                ("ollama/bge-m3", source_filter, source_filter),
            ) as cursor:
                plan = await cursor.fetchall()
            assert any("USING COVERING INDEX idx_chunks_model_source_id" in row[3] for row in plan)
            async with connection.execute(
                "SELECT count(*) FROM chunks WHERE embedding IS NOT NULL"
            ) as cursor:
                assert await cursor.fetchone() == (10,)

    asyncio.run(reopen())


@pytest.mark.parametrize("top_k", [1, 100, 1000])
def test_populated_cache_search_uses_native_vector_search(tmp_path, monkeypatch, top_k):
    from obsidian_knowledge_vendor.memweave.search.hybrid import HybridSearch

    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path)
    instance = Indexer(tmp_path, cache, VaultIndexConfig(), skip_probe=True)

    async def embed_query(text):
        return [1.0, *([0.0] * 1023)]

    async def exhaustive(*args, **kwargs):
        pytest.fail("populated caches must not fall back to fetching every vector")

    instance._store.embedding_provider.embed_query = embed_query
    monkeypatch.setattr(HybridSearch, "search", exhaustive)
    try:
        report = instance.search_report("no-keyword-match", top_k=top_k)
        assert report.mode == "hybrid"
        assert report.hits[0].path == "note-0.md"
        assert report.fusion == "rrf"
        assert report.hits[0].score == pytest.approx(50.0)
    finally:
        asyncio.run(instance._store.close())


@pytest.mark.parametrize("scoped", [False, True])
def test_vector_query_plan_never_scans_chunks(tmp_path, scoped):
    """Guard retrieval cost through the query plan, not machine-dependent wall time.

    The deployed regression scanned every chunk row, including its stored JSON
    embedding, to decide eligibility. Native KNN plus the covering index keeps
    chunk access to index lookups regardless of cache size.
    """
    from lib.vault_index.vector_search import IndexedHybridSearch
    from obsidian_knowledge_vendor.memweave import HybridConfig

    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=50)

    async def plan() -> list[str]:
        async with aiosqlite.connect(cache / "index.sqlite") as connection:
            await connection.enable_load_extension(True)
            await connection.load_extension(sqlite_vec.loadable_path())
            statements: list[str] = []
            await connection.set_trace_callback(statements.append)
            strategy = IndexedHybridSearch(HybridConfig(), path_prefix=f"{tmp_path}/wiki/" if scoped else "")
            await strategy.search(connection, "x", [1.0, *([0.0] * 1023)], "ollama/bge-m3", 1)
            await connection.set_trace_callback(None)
            (vector_sql,) = [sql for sql in statements if "embedding MATCH" in sql]
            async with connection.execute("EXPLAIN QUERY PLAN " + vector_sql) as cursor:
                return [row[3] for row in await cursor.fetchall()]

    steps = asyncio.run(plan())
    assert any(step.startswith("SCAN chunks_vec VIRTUAL TABLE") for step in steps)
    if scoped:
        assert "SEARCH chunks USING INDEX idx_chunks_path (path>? AND path<?)" in steps
    else:
        assert "SEARCH chunks USING COVERING INDEX idx_chunks_model_source_id (model=?)" in steps
    scans = [step for step in steps if step.startswith("SCAN")]
    assert all(step.startswith(("SCAN chunks_vec VIRTUAL TABLE", "SCAN n")) for step in scans), steps


@pytest.mark.parametrize("source_filter", [None, "memory", "sessions", "absent"])
def test_native_search_matches_exhaustive_scores_and_filters(tmp_path, source_filter):
    from lib.vault_index.vector_search import IndexedHybridSearch
    from obsidian_knowledge_vendor.memweave import HybridConfig
    from obsidian_knowledge_vendor.memweave.search.hybrid import HybridSearch

    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=30)
    database = cache / "index.sqlite"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.execute("UPDATE chunks SET model = 'other-model' WHERE id = '0'")
        connection.execute("UPDATE chunks SET source = 'sessions' WHERE id = '29'")
        for i in range(1, 29):
            cosine = -0.5 + i * 0.01
            connection.execute(
                "UPDATE chunks_vec SET embedding = ? WHERE id = ?",
                (struct.pack("1024f", cosine, math.sqrt(1 - cosine**2), *([0.0] * 1022)), str(i)),
            )
        connection.execute(
            "UPDATE chunks_vec SET embedding = ? WHERE id = '29'",
            (struct.pack("1024f", 0.6, 0.8, *([0.0] * 1022)),),
        )
        connection.execute(
            "INSERT INTO chunks_fts VALUES (?, ?, ?, ?, ?, 1, 1)",
            ("CardDAV", "29", str(tmp_path / "note-29.md"), "sessions", "ollama/bge-m3"),
        )

    async def retrieve():
        async with aiosqlite.connect(database) as connection:
            await connection.enable_load_extension(True)
            await connection.load_extension(sqlite_vec.loadable_path())
            args = (connection, "CardDAV", [1.0, *([0.0] * 1023)], "ollama/bge-m3", 1)
            expected = await HybridSearch().search(*args, source_filter=source_filter)
            actual = await IndexedHybridSearch(HybridConfig(), fusion="weighted").search(
                *args, source_filter=source_filter
            )
            assert [row.chunk_id for row in actual] == [row.chunk_id for row in expected]
            assert [row.score for row in actual] == pytest.approx([row.score for row in expected], abs=1e-6)
            if source_filter in {None, "sessions"}:
                assert actual[0].chunk_id == "29"
                assert actual[0].vector_score == pytest.approx(0.6)
                assert actual[0].text_score > 0
            elif source_filter == "absent":
                assert actual == []
            else:
                assert actual[0].vector_score == pytest.approx(-0.22)

    asyncio.run(retrieve())


@pytest.mark.parametrize("limit", [1, 1025])
def test_missing_embedding_and_large_request_keep_existing_behavior(tmp_path, limit):
    from lib.vault_index.vector_search import IndexedHybridSearch
    from obsidian_knowledge_vendor.memweave import HybridConfig
    from obsidian_knowledge_vendor.memweave.search.hybrid import HybridSearch

    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=2)

    async def retrieve():
        async with aiosqlite.connect(cache / "index.sqlite") as connection:
            await connection.enable_load_extension(True)
            await connection.load_extension(sqlite_vec.loadable_path())
            strategy = IndexedHybridSearch(HybridConfig(), fusion="weighted")
            row = await IndexedHybridSearch.vector_rows(
                connection, [1.0, *([0.0] * 1023)], "ollama/bge-m3", 1, None, ""
            )
            assert row[0].chunk_id == "0"
            with pytest.raises(ValueError, match=r"query_vec.*None"):
                await strategy.search(connection, "CardDAV", None, "ollama/bge-m3", limit)
            args = (connection, "CardDAV", [1.0, *([0.0] * 1023)], "ollama/bge-m3", limit)
            actual = await strategy.search(*args)
            expected = await HybridSearch().search(*args)
            assert [row.chunk_id for row in actual] == [row.chunk_id for row in expected]
            assert [row.score for row in actual] == pytest.approx([row.score for row in expected], abs=1e-6)

    asyncio.run(retrieve())


def test_missing_vector_extension_signals_caller_to_decide_fallback(tmp_path):
    from lib.vault_index.vector_search import IndexedHybridSearch
    from obsidian_knowledge_vendor.memweave import HybridConfig

    async def retrieve():
        async with aiosqlite.connect(tmp_path / "index.sqlite") as connection:
            await ensure_schema(connection)
            await connection.execute(
                "INSERT INTO chunks_fts VALUES ('CardDAV', '1', 'contacts.md', 'memory', 'model', 1, 1)"
            )
            with pytest.raises(ValueError, match="chunks_vec extension unavailable"):
                await IndexedHybridSearch(HybridConfig()).search(connection, "CardDAV", None, "model", 1)

    asyncio.run(retrieve())


def test_missing_embedding_does_not_hide_database_errors(tmp_path, monkeypatch):
    from lib.vault_index.vector_search import IndexedHybridSearch
    from obsidian_knowledge_vendor.memweave import HybridConfig

    async def retrieve():
        async with aiosqlite.connect(tmp_path / "index.sqlite") as connection:

            async def fail(sql):
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(connection, "execute", fail)
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                await IndexedHybridSearch(HybridConfig()).search(connection, "query", None, "model", 1)

    asyncio.run(retrieve())


def test_multi_chunk_notes_need_only_one_vector_scan(tmp_path, monkeypatch):
    from lib.vault_index.vector_search import IndexedHybridSearch

    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=150)
    with closing(sqlite3.connect(cache / "index.sqlite")) as connection, connection:
        connection.execute(
            "UPDATE chunks SET path = ? || (CAST(id AS INTEGER) / 3) || '.md'",
            (str(tmp_path / "note-"),),
        )
    instance = Indexer(tmp_path, cache, VaultIndexConfig(), skip_probe=True)
    scans = 0
    original = IndexedHybridSearch.vector_rows

    async def count_scan(*args):
        nonlocal scans
        scans += 1
        return await original(*args)

    async def embed_query(text):
        return [-1.0, *([0.0] * 1023)]

    monkeypatch.setattr(IndexedHybridSearch, "vector_rows", staticmethod(count_scan))
    instance._store.embedding_provider.embed_query = embed_query
    try:
        report = instance.search_report("no-keyword-match", min_score=0.0, top_k=5)
        assert report.mode == "hybrid"
        assert len(report.hits) == 5
        assert scans == 1
    finally:
        asyncio.run(instance._store.close())


def test_hybrid_document_pool_cannot_be_consumed_by_one_long_note(tmp_path):
    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=300)
    with closing(sqlite3.connect(cache / "index.sqlite")) as connection, connection:
        connection.execute(
            "UPDATE chunks SET path = ? WHERE cast(id AS int) < 297", (str(tmp_path / "long.md"),)
        )
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.execute(
            "UPDATE chunks_vec SET embedding = ?", (struct.pack("1024f", 1.0, *([0.0] * 1023)),)
        )
    instance = Indexer(tmp_path, cache, VaultIndexConfig(), skip_probe=True)

    async def embed_query(text):
        return [1.0, *([0.0] * 1023)]

    instance._store.embedding_provider.embed_query = embed_query
    try:
        report = instance.search_report("no-keyword-match")
        assert report.mode == "hybrid"
        assert {hit.path for hit in report.hits} == {"long.md", "note-297.md", "note-298.md", "note-299.md"}
    finally:
        asyncio.run(instance._store.close())


def test_exhausted_chunk_budget_reports_keyword_fallback_not_empty_hybrid(tmp_path):
    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=4100)
    with closing(sqlite3.connect(cache / "index.sqlite")) as connection, connection:
        connection.execute("UPDATE chunks SET path = ?", (str(tmp_path / "long.md"),))
        connection.execute("UPDATE chunks SET path = ? WHERE id = '0'", (str(tmp_path / "sub/semantic.md"),))
        connection.execute(
            "INSERT INTO chunks_fts VALUES ('needle', 'last', ?, 'memory', 'ollama/bge-m3', 1, 1)",
            (str(tmp_path / "eligible.md"),),
        )
    instance = Indexer(tmp_path, cache, VaultIndexConfig(), skip_probe=True)

    async def embed_query(text):
        return [1.0, *([0.0] * 1023)]

    instance._store.embedding_provider.embed_query = embed_query
    try:
        # A scoped query must not exhaust the 4096-chunk budget on the long
        # note, nor return the out-of-scope FTS hit instead of the vector match.
        scoped = instance.search_report("needle", path="sub")
        assert scoped.mode == "hybrid"
        assert [hit.path for hit in scoped.hits] == ["sub/semantic.md"]
        report = instance.search_report("needle")
        assert report.mode == "keyword"
        assert report.degraded_reason == "eligible document candidate budget exhausted"
        assert [hit.path for hit in report.hits] == ["eligible.md"]
    finally:
        asyncio.run(instance._store.close())


def test_hybrid_rewards_evidence_across_chunks_once_per_note(tmp_path):
    """Lexical match and best vector are in different sections of note 1."""
    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=40)
    with closing(sqlite3.connect(cache / "index.sqlite")) as connection, connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.execute(
            "UPDATE chunks_vec SET embedding = ? WHERE id = '1'",
            (struct.pack("1024f", 0.8, 0.6, *([0.0] * 1022)),),
        )
        connection.execute(
            "UPDATE chunks SET path = ?, text = 'CardDAV' WHERE id IN ('2','3')",
            (str(tmp_path / "note-1.md"),),
        )
        connection.execute(
            "INSERT INTO chunks_fts SELECT text, id, path, source, model, start_line, end_line FROM chunks"
        )

    instance = Indexer(
        tmp_path, cache, VaultIndexConfig(default_weight=1.1, fusion="weighted"), skip_probe=True
    )

    async def embed_query(text):
        return [1.0, *([0.0] * 1023)]

    instance._store.embedding_provider.embed_query = embed_query
    try:
        report = instance.search_report("CardDAV", top_k=2)
        assert report.mode == "hybrid"
        combined, semantic = json.loads(report.model_dump_json())["hits"]
        assert combined["path"] == "note-1.md"
        assert combined["vector_score"] == pytest.approx(0.8)
        assert 0.5 < combined["text_score"] < 1
        raw = 0.7 * combined["vector_score"] + 0.3 * combined["text_score"]
        assert combined["score"] == pytest.approx(round(raw * 100, 1) * 1.1)
        assert semantic["path"] == "note-0.md"
        assert "text_score" not in semantic
        assert semantic["vector_score"] == 1
    finally:
        asyncio.run(instance._store.close())


def test_rrf_uses_eligible_note_ranks_before_path_weights_and_threshold(tmp_path):
    cache = tmp_path / "cache"
    seed_cache(cache, tmp_path, count=5)
    with closing(sqlite3.connect(cache / "index.sqlite")) as connection, connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        for i in range(1, 5):
            cosine = 1.0 - i * 0.1
            connection.execute(
                "UPDATE chunks_vec SET embedding = ? WHERE id = ?",
                (struct.pack("1024f", cosine, math.sqrt(1 - cosine**2), *([0.0] * 1022)), str(i)),
            )
        connection.execute("UPDATE chunks SET path = ? WHERE id = '2'", (str(tmp_path / "note-1.md"),))
        connection.execute("UPDATE chunks SET text = 'CardDAV' WHERE id = '0'")
        connection.execute("UPDATE chunks SET text = 'CardDAV CardDAV' WHERE id = '3'")
        connection.execute(
            "INSERT INTO chunks_fts SELECT text, id, path, source, model, start_line, end_line FROM chunks ORDER BY id"
        )
        connection.execute(
            "INSERT INTO chunks_fts VALUES ('CardDAV notes', 'other', ?, 'memory', 'ollama/bge-m3', 1, 1)",
            (str(tmp_path / "other.md"),),
        )

    config = VaultIndexConfig.model_validate({"digest": {"deny_regex": ["note-0"]}, "default_weight": 1.5})
    instance = Indexer(tmp_path, cache, config, skip_probe=True)

    async def embed_query(text):
        return [1.0, *([0.0] * 1023)]

    instance._store.embedding_provider.embed_query = embed_query
    try:
        report = instance.search_report("CardDAV")
        assert report.fusion == "rrf"
        both, vector, text, last = report.hits
        assert both.path == "note-3.md"
        assert (both.vector_rank, both.text_rank) == (2, 1)
        assert both.score == pytest.approx(round(50 * (61 / 62 + 1), 1) * 1.5)
        assert (vector.vector_rank, vector.text_rank, vector.score) == (1, None, 75)
        assert (text.vector_rank, text.text_rank) == (None, 2)
        assert (last.vector_rank, last.text_rank) == (3, None)
        assert instance.search_report("CardDAV", min_score=76.0).hits == [both]
    finally:
        asyncio.run(instance._store.close())


def test_migrate_legacy_index_without_embedding_service(tmp_path):
    from obsidian_knowledge_vendor.memweave_core.int8 import migrate
    from obsidian_knowledge_vendor.memweave_core.vectors import centroid, read_vectors

    cache = tmp_path / "legacy"
    seed_cache(cache, tmp_path, count=3)

    async def convert():
        async with aiosqlite.connect(cache / "index.sqlite") as db:
            await db.enable_load_extension(True)
            await db.load_extension(sqlite_vec.loadable_path())
            await db.execute(
                "INSERT INTO embedding_cache SELECT 'p',model,'k',hash,embedding,1024,0 FROM chunks"
            )
            await migrate(db)
            await db.commit()
            await migrate(db)
            for table in ("chunks", "chunks_vec", "embedding_cache"):
                assert await db.execute_fetchall(
                    f"SELECT DISTINCT typeof(embedding),length(embedding) FROM {table}"  # noqa: S608 - fixed test tables
                ) == [("blob", 1024)]
            model = "ollama/bge-m3"
            query = await centroid(db, str(tmp_path / "note-0.md"), model)
            hits = await read_vectors(db, struct.pack("<1024f", *query), 3, model, None, "", None)
            assert hits[0].chunk_id == "0"
            assert hits[0].score == pytest.approx(1.0)

    asyncio.run(convert())
