"""Stored-vector retrieval through the real SQLite extension and CLI."""

import asyncio
import json
import sqlite3
import struct
from contextlib import closing
from types import SimpleNamespace

import pytest
import sqlite_vec

from lib.vault_index import search_budget, similar
from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.config import VaultIndexConfig
from lib.vault_index.index_generations import publish_generation
from lib.vault_index.mcp_server import create_server
from lib.vault_index.similar import similar_notes
from tests.test_vector_latency import seed_cache


@pytest.fixture
def notes(tmp_path, monkeypatch):
    monkeypatch.setenv("OBSIDIAN_KNOWLEDGE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MEMWEAVE_EMBEDDING_API_BASE", "offline")
    root = default_cache_dir(tmp_path)
    root.mkdir(parents=True)
    cache = root / "generation-a"
    seed_cache(cache, tmp_path, count=6)
    (tmp_path / "wiki").mkdir()
    with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        for i, (name, x, y) in enumerate(
            [
                ("seed", 1, 0),
                ("seed", 0, 1),
                ("wiki/close", 0.6, 0.8),
                ("wiki/close", 0, 1),
                ("wiki/other", 1, 0),
                ("hidden", 0.8, 0.6),
            ]
        ):
            path = tmp_path / f"{name}.md"
            path.write_text(name)
            db.execute("UPDATE chunks SET path = ?, text = ? WHERE id = ?", (str(path), name, str(i)))
            db.execute(
                "UPDATE chunks_vec SET embedding = ? WHERE id = ?",
                (struct.pack("<1024f", x, y, *([0.0] * 1022)), str(i)),
            )
    publish_generation(root, cache)
    return cache


def test_related_mcp_offline(tmp_path, notes):
    async def exercise():
        server = create_server(tmp_path)
        result = await server.call_tool(
            "vault_search", {"query": "seed.md", "similar": True, "path": "wiki", "explain": True}
        )
        assert result[1]["mode"] == "similar"
        details = result[1]["diagnostics"]
        assert details["accelerator"] == "exact"
        assert not details["pool_saturated"]
        assert details["candidates"] == {"vector": 3, "notes": 2}
        assert {"centroid", "filtering", "vector", "excerpts", "total"} == details["timings_ms"].keys()
        hits = result[1]["hits"]
        (first,) = hits[0]["excerpts"]
        assert first["text"] == "wiki/close" and first["vector_score"] == pytest.approx(0.9899495)
        assert [h["path"] for h in hits] == ["wiki/close.md", "wiki/other.md"]
        assert [h["score"] for h in hits] == [99.0, 70.7]

    asyncio.run(exercise())


def test_related_policy(tmp_path, notes):
    config = VaultIndexConfig.model_validate(
        {
            "digest": {"deny_regex": ["hidden"]},
            "weights": [{"regex": "other", "multiplier": 2}],
        }
    )

    def search(seed="seed.md", *, all_paths=False, top_k=5):
        return similar_notes(tmp_path, notes, config, seed, top_k=top_k, all_paths=all_paths, path=None).hits

    assert [h.path for h in search()] == ["wiki/other.md", "wiki/close.md"]
    assert [h.path for h in search(top_k=1)] == ["wiki/other.md"]
    assert {h.path for h in search(all_paths=True)} == {"wiki/close.md", "wiki/other.md", "hidden.md"}
    (tmp_path / "wiki/close.md").rename(tmp_path / "moved.md")
    assert [h.path for h in search()] == ["wiki/other.md"]
    with pytest.raises(ValueError, match="eligible"):
        search("hidden.md")
    with pytest.raises(ValueError, match="escapes"):
        search("../escape.md")
    (tmp_path / "absent.md").touch()
    with pytest.raises(ValueError, match="no usable"):
        search("absent.md")
    (notes / "embedder-fingerprint.txt").write_text("keyword-only")
    with pytest.raises(ValueError, match="ready vector index"):
        search()


def test_related_expands_past_duplicates_and_bounds_scans(tmp_path):
    cache = tmp_path / "generation-a"
    seed_cache(cache, tmp_path, count=4100)
    for i in range(51):
        (tmp_path / f"note-{i}.md").touch()

    def search():
        return similar_notes(
            tmp_path, cache, VaultIndexConfig(), "note-0.md", top_k=5, path=None, all_paths=False
        )

    with pytest.raises(ValueError, match="budget exhausted"):
        with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
            db.execute("UPDATE chunks SET path = ? WHERE id != '0'", (str(tmp_path / "note-1.md"),))
        search()
    with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
        db.execute(
            "UPDATE chunks SET path = ? || id || '.md' WHERE CAST(id AS INTEGER) <= 50",
            (str(tmp_path / "note-"),),
        )
        db.execute("DELETE FROM chunks WHERE CAST(id AS INTEGER) > 250")
    assert len(search().hits) == 5
    with closing(sqlite3.connect(cache / "index.sqlite")) as db, db:
        db.execute("ALTER TABLE chunks RENAME TO unavailable")
    with pytest.raises(ValueError, match="lookup failed"):
        search()


def test_cold_scan_uses_whole_command_deadline(tmp_path, monkeypatch):
    cache = tmp_path / "generation-a"
    seed_cache(cache, tmp_path, count=250)
    (tmp_path / "note-0.md").touch()
    (tmp_path / "note-1.md").touch()
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(search_budget, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(similar, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def run():
        return similar_notes(
            tmp_path, cache, VaultIndexConfig(), "note-0.md", top_k=1, path=None, all_paths=False
        )

    original = similar.IndexedHybridSearch.vector_rows

    async def cold_scan(*args, **kwargs):
        clock.now += 8
        return await original(*args, **kwargs)

    monkeypatch.setattr(similar.IndexedHybridSearch, "vector_rows", staticmethod(cold_scan))
    with search_budget.command_deadline(30):
        assert run().hits[0].path == "note-1.md"
    with search_budget.command_deadline(3), pytest.raises(ValueError, match="interrupted"):
        run()


def test_related_telemetry_excludes_source_content(tmp_path, notes, monkeypatch):
    events = tmp_path / "events.jsonl"
    monkeypatch.setenv("MEMWEAVE_TELEMETRY", "1")
    monkeypatch.setenv("MEMWEAVE_TELEMETRY_FILE", str(events))
    similar_notes(tmp_path, notes, VaultIndexConfig(), "seed.md", top_k=5, all_paths=True, path=None)
    event = json.loads(events.read_text())
    assert event.pop("duration_ms") >= 0
    assert event == {"component": "memweave", "operation": "search", "count": 3, "status": "ok"}
