"""Exact lookup and promotion use indexed content and normal visibility rules."""

import asyncio
import json
import sqlite3
import sys

import pytest

from lib.vault_index import cli, indexer
from lib.vault_index.config import DigestFilter, VaultIndexConfig
from lib.vault_index.explain import explain_search
from lib.vault_index.index_generations import publish_generation
from lib.vault_index.models import Hit


@pytest.fixture
def indexed(tmp_path):
    for path, text in {
        "wiki/a.md": "See dev-123 or get_user_name and IP.",
        "wiki/sub/b.md": "report-DEV-123-final.md",
        "wiki/near.md": "DEV 123 DEV_123 subDEV-123 DEV-123_x DEV-1234 get user name IPv6",
        "other/c.md": "DEV-123",
    }.items():
        note = tmp_path / path
        note.parent.mkdir(exist_ok=True, parents=True)
        note.write_text(text)
    root = indexer.default_cache_dir(tmp_path)
    cache = root / "generation-a"
    config = VaultIndexConfig(digest=DigestFilter(allow_regex=["^wiki/"]))
    instance = indexer.Indexer(tmp_path, cache, config, vector_enabled=False)
    instance.full_reindex()
    publish_generation(root, cache)
    try:
        yield instance
    finally:
        asyncio.run(instance._store.close())


def test_identifier_visibility_and_boundaries(indexed):
    report = indexed.search_report("DEV-123", mode="identifier", explain=True)
    assert report.mode == "identifier"
    assert report.degraded_reason is None
    assert {h.path for h in report.hits} == {"wiki/a.md", "wiki/sub/b.md"}
    assert "exact identifier" in explain_search(report)
    assert indexed.search("DEV-123", mode="identifier", path="wiki/sub", top_k=1)[0].path == "wiki/sub/b.md"
    assert (
        indexed.search("DEV-123", mode="identifier", path="other", override_digest_filter=True)[0].path
        == "other/c.md"
    )
    assert indexed.search("DEV-124", mode="identifier") == []
    with pytest.raises(ValueError, match="one key"):
        indexed.search("DEV-123 OR IP", mode="identifier")


def test_automatic_promotion(indexed, monkeypatch):
    assert indexed.search("get_user_name example", top_k=1)[0].identifier_match
    other = Hit(path="wiki/near.md", score=999)
    monkeypatch.setattr(indexed, "_semantic_hits", lambda *_: [other, Hit(path="wiki/a.md", score=1)])
    hits = indexed.search("where is DEV-123?", mode="hybrid")
    assert len(hits) == 3 and hits[-1].path == other.path
    assert hits[0].identifier_match and "dev-123" in hits[0].snippet.lower()
    for query in ("DEV-124", "DEV-123 and DEV-124", "IP"):
        assert indexed.search(query, top_k=1)[0].path == other.path
    assert indexed.search("DEV-123", mode="vector", top_k=1)[0].path == other.path


def test_short_identifier_cli(indexed, monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "obsidian-knowledge",
            "search",
            "IP",
            "--mode",
            "identifier",
            "--vault",
            str(indexed.vault_root),
            "--json",
        ],
    )
    assert cli.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "identifier"
    assert [h["path"] for h in data["hits"] if h["identifier_match"]] == ["wiki/a.md"]


def test_database_failure_is_not_a_miss(indexed, monkeypatch):
    def fail(*args, **kwargs):
        raise sqlite3.DatabaseError("damaged")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", fail)
        with pytest.raises(sqlite3.DatabaseError, match="damaged"):
            indexed.search("DEV-123", mode="identifier")
