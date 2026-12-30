"""Search-process isolation, invalidation, and real SQLite vector parity."""

import asyncio
import json
import sqlite3
from contextlib import closing

import aiosqlite
import pytest
import sqlite_vec

from lib.vault_index import search_worker, vector_mirror
from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.index_generations import publish_generation
from lib.vault_index.mcp_server import create_server
from lib.vault_index.models import SearchDiagnostics
from lib.vault_index.vector_search import IndexedHybridSearch
from tests.test_vector_latency import seed_cache


@pytest.fixture
def published(tmp_path, monkeypatch):
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_CACHE_ROOT", str(tmp_path / "cache"))
    root = default_cache_dir(tmp_path)
    root.mkdir(parents=True)
    generation = root / "generation-a"
    seed_cache(generation, tmp_path, count=8)
    for i in range(8):
        (tmp_path / f"note-{i}.md").write_text("indexed text")
    publish_generation(root, generation)
    return generation / "index.sqlite"


def remove_vector(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.execute("DELETE FROM chunks_vec WHERE id='0'")


def test_warm_reads_match_disk_and_cannot_reuse_a_stale_mirror(published, tmp_path, monkeypatch):
    query = [1.0] + [0.0] * 1023
    mirror = vector_mirror.VectorMirror()

    async def read(path, *, repeat=False):
        async with aiosqlite.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            await db.enable_load_extension(True)
            await db.load_extension(sqlite_vec.loadable_path())
            await db.enable_load_extension(False)
            await db.execute("BEGIN")
            details = SearchDiagnostics()
            args = (db, query, "ollama/bge-m3", 5, None, "")
            rows = await IndexedHybridSearch.vector_rows(*args, details)
            if repeat:
                assert await IndexedHybridSearch.vector_rows(*args) == rows
            return [(r.path, r.score) for r in rows], details.timings_ms

    baseline, _ = asyncio.run(read(published))
    token = vector_mirror.MIRROR.set(mirror)
    try:
        mirror.prepare(published)
        cold, stats = asyncio.run(read(published, repeat=True))
        assert cold == baseline
        assert "cache_fill" in stats
        mirror.prepare(published)
        hot, stats = asyncio.run(read(published))
        assert hot == baseline and "cache_hit" in stats
        # Commit after the worker checks the version, before the query takes its snapshot.
        remove_vector(published)
        changed, stats = asyncio.run(read(published))
        assert "cache_disk" in stats and baseline[0] not in changed
        mirror.prepare(published)
        refreshed, stats = asyncio.run(read(published))
        assert refreshed == changed and "cache_update" in stats
        generation = published.parent.parent / "generation-b"
        seed_cache(generation, tmp_path, count=8)
        publish_generation(generation.parent, generation)
        new = generation / "index.sqlite"
        assert "cache_disk" in asyncio.run(read(new))[1]
        mirror.prepare(new)
        assert asyncio.run(read(new))[0] == baseline
        monkeypatch.setattr(vector_mirror, "MAX_BYTES", 1)
        mirror.prepare(published)
        assert mirror.connection is None
        refreshed, stats = asyncio.run(read(published))
        assert refreshed == changed and "cache_disk" in stats
        empty = tmp_path / "empty"
        empty.touch()
        mirror.prepare(empty)
        assert mirror.connection is None

        async def failed_mount():
            async with aiosqlite.connect(":memory:") as db:
                await db.set_progress_handler(lambda: 1, 1)
                assert not await mirror.mount(db)

        asyncio.run(failed_mount())
    finally:
        mirror.close()
        vector_mirror.MIRROR.reset(token)


def test_incremental_mirror_matches_disk_across_block_changes(published):
    mirror = vector_mirror.VectorMirror()
    mirror.prepare(published)
    original = mirror.connection
    assert original is not None

    def check():
        mirror.prepare(published)
        assert mirror.connection is original and mirror.stage == "cache_update"
        for table in ("chunks_vec_chunks", "chunks_vec_rowids", "chunks_vec_vector_chunks00"):
            rows = f"SELECT _rowid_, * FROM {{}}.{table} ORDER BY _rowid_"  # noqa: S608 -- fixed test tables.
            assert (
                original.execute(rows.format("main")).fetchall()
                == original.execute(rows.format("disk")).fetchall()
            )

    try:
        with closing(sqlite3.connect(published)) as db:
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            with db:
                db.execute("DELETE FROM chunks_vec WHERE id IN ('0','2')")
                db.execute("INSERT INTO chunks_vec VALUES ('0', zeroblob(4096))")
            with db:
                db.execute("INSERT INTO chunks_vec SELECT 'new', embedding FROM chunks_vec WHERE id='1'")
            check()
            with db:
                db.executemany(
                    "INSERT INTO chunks_vec VALUES (?, zeroblob(4096))", [(str(i),) for i in range(8, 1025)]
                )
            check()
            with db:
                db.execute("DELETE FROM chunks_vec WHERE id != '1024'")
            check()
            # A cold copy must preserve non-contiguous physical block IDs too.
            mirror.close()
            mirror.prepare(published)
            assert mirror.connection.execute(
                "SELECT embedding FROM chunks_vec WHERE id='1024'"
            ).fetchone() == (bytes(4096),)
    finally:
        mirror.close()


def test_mirror_reloads_unknown_writes_and_model_changes(published):
    mirror = vector_mirror.VectorMirror()
    try:
        mirror.prepare(published)
        with closing(sqlite3.connect(published)) as db:
            db.enable_load_extension(True)
            sqlite_vec.load(db)
            with db:
                db.execute("UPDATE chunks_vec SET embedding=zeroblob(4096) WHERE id='0'")
            mirror.prepare(published)
            assert mirror.stage == "cache_fill"
            assert mirror.connection.execute("SELECT embedding FROM chunks_vec WHERE id='0'").fetchone() == (
                bytes(4096),
            )
            with db:
                db.execute("UPDATE chunks SET model='new'")
                db.execute("DELETE FROM chunks_vec WHERE id='0'")
            mirror.prepare(published)
            assert mirror.connection is not None and mirror.stage == "cache_fill"
    finally:
        mirror.close()


def test_pipe_is_reusable_and_does_not_dispatch_other_commands(tmp_path, published):
    requests = [
        ["--vault", str(tmp_path), "--json", "--mode", "keyword", "--", "--help"],
        ["--vault", str(tmp_path), "--json", "--similar", "--all", "--explain", "--", "note-0.md"],
        ["--vault", str(tmp_path), "--json", "--similar", "--all", "--explain", "--", "note-0.md"],
        ["--vault", str(tmp_path), "--json", "--similar", "--", "missing.md"],
    ]
    source = tmp_path / "requests"
    output = tmp_path / "responses"
    source.write_bytes(b"".join(json.dumps(a).encode() + b"\n" for a in requests))
    with source.open("rb") as reader, output.open("wb") as writer:
        search_worker.serve(reader, writer)
    out = output.open("rb")

    def frame():
        return out.read(int.from_bytes(out.read(4), "big"))

    assert json.loads(frame())["mode"] == "keyword"
    assert "cache_fill" in json.loads(frame())["diagnostics"]["timings_ms"]
    assert "cache_hit" in json.loads(frame())["diagnostics"]["timings_ms"]
    assert frame().startswith(b"!")
    out.close()


def test_server_reuses_worker_and_expires_idle_child(tmp_path, published, monkeypatch):
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_WARM_SEARCH", "1")

    async def run():
        server = create_server(tmp_path)
        args = {"query": "note-0.md", "similar": True, "all_paths": True, "explain": True}

        async def query():
            result = await server.call_tool("vault_search", args)
            return result[1]["diagnostics"]["timings_ms"]

        assert "cache_fill" in await query()
        monkeypatch.setattr(search_worker, "IDLE_SECONDS", 0)
        assert "cache_hit" in await query()
        await asyncio.sleep(0.1)
        assert "cache_fill" in await query()
        await asyncio.sleep(0.1)

    asyncio.run(run())


def test_worker_errors_cancel_and_restart(tmp_path, monkeypatch):
    async def exercise():
        worker = search_worker.SearchWorker()
        worker.stop()
        args = ["--vault", str(tmp_path), "--json", "--", "test"]
        with pytest.raises(ValueError, match="index absent"):
            await worker.search(args)
        child = worker.process
        assert child is not None
        with pytest.raises(ValueError, match="worker exited"):
            await worker.search(["--bad-option"])
        assert child.returncode is not None
        started = asyncio.Event()
        spawn = asyncio.create_subprocess_exec

        async def signal_spawn(*args, **kwargs):
            process = await spawn(*args, **kwargs)
            started.set()
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", signal_spawn)
        task = asyncio.create_task(worker.search(args))
        async with asyncio.timeout(10):
            await started.wait()
        child = worker.process
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert child.returncode is not None and worker.process is None
        worker.stop()

    asyncio.run(exercise())
