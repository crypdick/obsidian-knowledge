"""Exercise native binary shortlist generation, exact reranking, and WAL publication."""

import asyncio
import json
import sqlite3
import struct
from contextlib import closing

import aiosqlite
import pytest
import sqlite_vec

from lib.vault_index import ann
from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.index_generations import publish_generation
from lib.vault_index.index_lock import index_lock
from lib.vault_index.index_worker import IndexWorker
from lib.vault_index.models import SearchDiagnostics
from lib.vault_index.vector_search import IndexedHybridSearch
from tests.test_vector_latency import seed_cache

MODEL = "ollama/bge-m3"
QUERY = [1.0, *([0.0] * 1023)]
BLOB = struct.pack("<1024f", *QUERY)


@pytest.fixture
def vectors(tmp_path, monkeypatch):
    monkeypatch.delenv("OBSIDIAN_KNOWLEDGE_ANN", raising=False)
    monkeypatch.setattr(ann, "MIN_CHUNKS", 8)
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_CACHE_ROOT", str(tmp_path / "cache"))
    root = default_cache_dir(tmp_path)
    root.mkdir(parents=True)
    cache = root / "generation-a"
    seed_cache(cache, tmp_path, count=40)
    with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.execute("PRAGMA journal_mode = WAL")
        # Hide the exact match plus two decoys by three independent constraints.
        db.execute("UPDATE chunks SET path = 'wiki-other/test.md' WHERE id = '0'")
        db.execute("UPDATE chunks SET model = 'old' WHERE id = '1'")
        db.execute("UPDATE chunks SET source = 'sessions' WHERE id = '2'")
        db.execute("UPDATE chunks SET path = 'wiki/' || id || '.md' WHERE id != '0'")
        for i, (x, y) in enumerate([(1.0, 0.0), (1.0, 0.0), (0.6, 0.8), (0.8, 0.6)], 1):
            vector = struct.pack("<1024f", x, y, *([0.0] * 1022))
            db.execute("UPDATE chunks_vec SET embedding = ? WHERE id = ?", (vector, str(i)))
    publish_generation(root, cache)
    return cache


async def read(db, pool=2):
    diagnostics = SearchDiagnostics()
    rows = await IndexedHybridSearch.vector_rows(db, QUERY, MODEL, pool, "memory", "wiki/", diagnostics)
    return diagnostics.accelerator, rows


def test_worker_build_rerank_and_exact_override(vectors, tmp_path, monkeypatch):
    async def exercise():
        worker = IndexWorker(tmp_path)
        assert worker.target == vectors
        await worker.scan()
        await worker.settle()
        async with aiosqlite.connect(vectors / "index.sqlite") as db:
            await db.enable_load_extension(True)
            await db.load_extension(sqlite_vec.loadable_path())
            ids = await ann.shortlist(db, BLOB, 2, MODEL, "memory", "wiki/")
            assert len(json.loads(ids)) == 16
            assert not {"0", "1", "2"}.intersection(json.loads(ids))
            accelerator, rows = await read(db)
            assert accelerator == "ann"
            assert [row.chunk_id for row in rows] == ["4", "3"]
            assert [row.score for row in rows] == pytest.approx([0.8, 0.6])
            assert (await read(db, pool=20))[0] == "exact"
            assert await ann.shortlist(db, BLOB, 4096, MODEL, None, "") is None
            monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_ANN", "exact")
            ann.refresh_ann(vectors)
            assert await read(db) == ("exact", rows)

    asyncio.run(exercise())


def test_snapshot_and_incremental_refresh(vectors):
    path = vectors / "index.sqlite"
    ann.refresh_ann(vectors)

    async def exercise():
        async with aiosqlite.connect(path) as db:
            await db.enable_load_extension(True)
            await db.load_extension(sqlite_vec.loadable_path())
            await db.execute("BEGIN")
            assert (await read(db))[0] == "ann"
            # No extension required for trigger invalidation.
            with closing(sqlite3.connect(path)) as writer, writer:
                writer.execute("DELETE FROM chunks WHERE id = '4'")
                writer.execute("UPDATE chunks SET source = 'sessions' WHERE id = '3'")
                writer.execute("INSERT OR REPLACE INTO chunks SELECT * FROM chunks WHERE id = '5'")
                assert writer.execute("SELECT count(*) FROM ann_signs WHERE bits IS NULL").fetchone() == (2,)
            assert (await read(db))[0] == "ann"
            await db.rollback()
            assert (await read(db))[0] == "exact"
            with index_lock(vectors, exclusive=True):
                ann.refresh_ann(vectors)
            assert (await read(db))[0] == "exact"
            ann.refresh_ann(vectors)
            accelerator, rows = await read(db)
            assert accelerator == "ann"
            assert all(row.chunk_id not in {"3", "4"} for row in rows)

    asyncio.run(exercise())


def test_optional_lookup_failure_and_cancellation(vectors):
    ann.refresh_ann(vectors)

    async def exercise():
        async with aiosqlite.connect(vectors / "index.sqlite") as db:
            # No sqlite-vec functions on this connection: accelerator must decline.
            assert await ann.shortlist(db, BLOB, 1, MODEL, None, "") is None
            await db.set_progress_handler(lambda: 1, 1)
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                await ann.shortlist(db, BLOB, 1, MODEL, None, "")

    asyncio.run(exercise())


def test_no_partial_accelerator_after_failed_build(vectors, monkeypatch):
    monkeypatch.setattr(ann, "MIN_CHUNKS", 1000)
    ann.refresh_ann(vectors)
    path = vectors / "index.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='ann_signs'").fetchall()
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.execute("DROP TABLE chunks_vec")
    monkeypatch.setattr(ann, "MIN_CHUNKS", 8)
    ann.refresh_ann(vectors)
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'ann_%'").fetchall()
