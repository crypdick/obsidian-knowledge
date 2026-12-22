"""Foreground progress follows embedding checkpoints without changing stdout."""

from __future__ import annotations

import re
import sys
import time
from types import SimpleNamespace

import pytest

from lib.vault_index import cli, dirty_paths
from lib.vault_index.cache_paths import default_cache_dir
from lib.vault_index.embeddings import OllamaEmbeddingProvider
from lib.vault_index.index_generations import active_cache
from obsidian_knowledge_vendor.memweave.exceptions import EmbeddingError

SUMMARY = "Indexed: 1, Skipped: 0, Deleted: 0\n"
NOTE_NAME = "private-note-name.md"
NOTE_TEXT = "privatebodymarker"


@pytest.fixture
def long_note(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / NOTE_NAME
    note.write_text(
        "\n\n".join(f"## Paragraph {i}\n{NOTE_TEXT} " + "synthetic text " * 65 for i in range(20))
    )
    monkeypatch.setattr(sys, "argv", ["obsidian-knowledge", "reindex", "--vault", str(vault)])
    return note


@pytest.mark.parametrize("interactive", [True, False])
def test_long_note_reports_ready_chunks_and_cache_hits(
    long_note, interactive, monkeypatch, capsys, fake_ollama
):
    monkeypatch.setattr(sys.stderr, "isatty", lambda: interactive)
    fake_ollama.delay = 0.15
    embed_batch = OllamaEmbeddingProvider.embed_batch
    during = []

    async def observe_batch(provider, texts):
        during.append(capsys.readouterr())
        return await embed_batch(provider, texts)

    monkeypatch.setattr(OllamaEmbeddingProvider, "embed_batch", observe_batch)

    assert cli.main() == 0
    assert len(during) >= 2
    assert all(output.out == "" for output in during)
    final = capsys.readouterr()
    assert final.out == SUMMARY
    stderr = "".join(output.err for output in during) + final.err
    assert NOTE_NAME not in stderr
    assert NOTE_TEXT not in stderr
    total = len(fake_ollama.texts)
    if interactive:
        assert f"0/{total} chunks ready (0 cached)" in during[0].err
        assert re.search(rf"[1-9]\d*/{total} chunks ready \(0 cached\)", during[1].err)
        assert f"{total}/{total} chunks ready (0 cached)" in final.err
        assert final.err.rstrip().endswith("1/1 operations")
    else:
        assert stderr == ""

    # A second path reuses the same chunk embeddings without making HTTP requests.
    requests = fake_ollama.requests
    (long_note.parent / "same-content.md").write_bytes(long_note.read_bytes())
    assert cli.main() == 0
    assert fake_ollama.requests == requests
    output = capsys.readouterr()
    assert output.out == "Indexed: 1, Skipped: 1, Deleted: 0\n"
    if interactive:
        assert f"{total}/{total} chunks ready ({total} cached)" in output.err
    else:
        assert output.err == ""


def test_failed_batch_does_not_report_completion_or_publish(long_note, monkeypatch, capsys, fake_ollama):
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    fake_ollama.delay = 0.15
    embed_batch = OllamaEmbeddingProvider.embed_batch

    async def fail_after_first_batch(provider, texts):
        if fake_ollama.requests:
            return [[] for _ in texts]
        return await embed_batch(provider, texts)

    monkeypatch.setattr(OllamaEmbeddingProvider, "embed_batch", fail_after_first_batch)
    with pytest.raises(EmbeddingError, match="Incomplete embeddings"):
        cli.main()
    output = capsys.readouterr()
    assert output.out == ""
    progress = re.findall(r"(\d+)/(\d+) chunks ready \(0 cached\)", output.err)
    assert [int(ready) for ready, _ in progress] == [0, len(fake_ollama.texts)]
    assert all(int(ready) < int(total) for ready, total in progress)
    assert "1/1 operations" not in output.err
    assert output.err.endswith("\n")
    assert active_cache(default_cache_dir(long_note.parent)) is None

    monkeypatch.setattr(OllamaEmbeddingProvider, "embed_batch", embed_batch)
    # Advance only the queue clock past the existing failure backoff.
    monkeypatch.setattr(dirty_paths, "time", SimpleNamespace(time=lambda: time.time() + 61))
    assert cli.main() == 0
    output = capsys.readouterr()
    assert output.out == SUMMARY
    cached = progress[-1][0]
    assert f"{cached}/{len(fake_ollama.texts)} chunks ready ({cached} cached)" in output.err
    assert active_cache(default_cache_dir(long_note.parent)) is not None
