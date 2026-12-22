"""CLI parser dispatch contracts."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from lib.vault_index import cli
from lib.vault_index.cli import SearchTimeoutError
from lib.vault_index.models import IndexBusyError


def run_main(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["obsidian-knowledge", *arguments])
    return cli.main()


def test_main_lightweight_dispatches(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(cli, "setup", lambda vault, **kwargs: calls.append(("setup", vault, kwargs)))
    assert run_main(monkeypatch, "setup", "--vault", str(tmp_path), "--skip-claude-plugin") == 0
    assert calls[0][0] == "setup"
    assert calls[0][2] == {"skip_claude_plugin": True, "skip_guards": False}
    assert run_main(monkeypatch, "setup", "--vault", str(tmp_path), "--skip-guards") == 0
    assert calls[-1][2] == {"skip_claude_plugin": False, "skip_guards": True}

    monkeypatch.setattr(cli, "resolve_vault", lambda _vault: tmp_path)
    monkeypatch.setattr(cli, "init_vault_index", lambda path: calls.append(("init", path)))
    assert run_main(monkeypatch, "init-vault-index") == 0
    assert calls[-1] == ("init", cli.preferences_path())

    monkeypatch.setattr(cli, "run_vault_file_command", lambda args, parser: 6)
    assert run_main(monkeypatch, "read", "note.md", "--vault", str(tmp_path)) == 6
    monkeypatch.setattr(cli, "run_papercut", lambda **kwargs: 5)
    assert run_main(monkeypatch, "papercut", "friction", "--vault", str(tmp_path)) == 5
    monkeypatch.setattr(cli, "run_retrieval_command", lambda args: 4)
    assert run_main(monkeypatch, "search", "query", "--vault", str(tmp_path)) == 4

    monkeypatch.setattr(cli, "run_hook_entrypoint", lambda *args, **kwargs: 3)
    assert run_main(monkeypatch, "_hook", "stop", "--kind", "capture-session") == 3
    assert capsys.readouterr().err == ""


def test_main_install_rules_success_and_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("lib.vault_index.guard_install.install_rules", lambda base: base / "rules.toml")
    monkeypatch.chdir(tmp_path)
    assert run_main(monkeypatch, "install-rules") == 0
    assert f"Installed i-insist rules: {tmp_path / 'rules.toml'}" in capsys.readouterr().out

    monkeypatch.setattr(
        "lib.vault_index.guard_install.install_rules",
        lambda _base: (_ for _ in ()).throw(OSError("read-only")),
    )
    assert run_main(monkeypatch, "install-rules", "--global") == 2
    assert "i-insist setup failed: read-only" in capsys.readouterr().err


@pytest.mark.parametrize("outcome", ["success", "busy", "timeout"])
def test_main_reindex_outcomes(tmp_path, monkeypatch, capsys, outcome):
    monkeypatch.setattr(cli, "resolve_vault", lambda _vault: tmp_path)
    monkeypatch.setattr(cli, "default_cache_dir_for_vault", lambda _vault: tmp_path / "cache")

    def reindex(vault, *, force):
        assert vault == tmp_path
        assert force
        if outcome == "busy":
            raise IndexBusyError("busy")
        if outcome == "timeout":
            raise SearchTimeoutError("slow")
        return SimpleNamespace(indexed=2, skipped=1, deleted=3)

    monkeypatch.setattr("lib.vault_index.index_worker.foreground_reindex", reindex)
    code = run_main(monkeypatch, "reindex", "--vault", str(tmp_path), "--force")
    assert code == {"success": 0, "busy": 0, "timeout": 124}[outcome]
    output = capsys.readouterr()
    expected = {"success": "Indexed: 2", "busy": "another index operation", "timeout": "timed out"}
    assert expected[outcome] in output.out + output.err


def test_reindex_progress_is_interactive_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "resolve_vault", lambda _vault: tmp_path)
    monkeypatch.setattr(cli, "default_cache_dir_for_vault", lambda _vault: tmp_path / "cache")
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)

    def reindex(vault, *, force, progress, embedding_progress):
        assert "discovering files" in capsys.readouterr().err
        progress(0, 2)
        progress(2, 2)
        return SimpleNamespace(indexed=2, skipped=0, deleted=0)

    monkeypatch.setattr("lib.vault_index.index_worker.foreground_reindex", reindex)
    assert run_main(monkeypatch, "reindex", "--vault", str(tmp_path)) == 0
    output = capsys.readouterr()
    assert "2/2 operations" in output.err
    assert "Reindexing" not in output.out
    assert "Indexed: 2" in output.out


def test_reindex_progress_throttles_and_handles_empty(capsys, monkeypatch):
    monkeypatch.setattr(cli.time, "monotonic", lambda: 1.0)
    progress = cli.ReindexProgress()
    progress.close()
    progress(0, 0)
    progress(1, 2)
    progress.embedding(2, 8, 2)
    progress.embedding(3, 8, 2)
    progress.embedding(8, 8, 2)
    progress(2, 3)
    progress.close()
    output = capsys.readouterr().err
    assert "0/0" in output
    assert "1/2" not in output
    assert "2/8 chunks ready (2 cached)" in output
    assert "3/8 chunks ready" not in output
    assert "8/8 chunks ready (2 cached)" in output
    assert output.rstrip().endswith("2/3 operations")
