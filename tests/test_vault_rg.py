"""Visible, bounded, live filesystem regex search."""

import os
from pathlib import Path

import pytest

from lib.vault_index.vault_rg import MAX_FILE_BYTES, MAX_RESULT_BYTES, rg_vault_files


def test_regex_search_preserves_utf8_and_context_across_crlf(tmp_path: Path):
    (tmp_path / "note.md").write_bytes("A\r\nCafé, Dec 23\r\nB\r\n".encode())
    (tmp_path / "state.json").write_text('{"name":"Éclair"}')
    report = rg_vault_files(tmp_path, r"café, \w+ \d+|éclair", ignore_case=True, context=1)
    assert report.model_dump() == {
        "matches": [
            {"path": "note.md", "line": 2, "text": "Café, Dec 23", "before": ["A"], "after": ["B"]},
            {"path": "state.json", "line": 1, "text": '{"name":"Éclair"}', "before": [], "after": []},
        ],
        "truncated": False,
        "counts": {},
        "files": [],
        "skipped_large_files": 0,
    }
    assert not rg_vault_files(tmp_path, "éclair").matches


def test_globs_filter_relative_to_roots_without_duplicate_files(tmp_path: Path):
    root = tmp_path / "wiki"
    nested = root / "sub"
    nested.mkdir(parents=True)
    for name in ["a.md", "b.csv", "other.md", "sub/z.md", "sub/x.json"]:
        (root / name).write_text("abc\na.c\na.c")
    roots = ["wiki/b.csv", "wiki", "wiki/sub", "wiki/b.csv"]
    report = rg_vault_files(
        tmp_path,
        "a.c",
        roots,
        include=["*.csv", "*.md"],
        exclude=["other*", "sub/*"],
        fixed_strings=True,
        count=True,
    )
    assert report.counts == {"wiki/b.csv": 2, "wiki/a.md": 2, "wiki/sub/z.md": 2}
    assert not report.truncated
    listed = rg_vault_files(tmp_path, "a.c", roots, include=["*.md"], files_with_matches=True)
    assert listed.files == ["wiki/a.md", "wiki/other.md", "wiki/sub/z.md"]
    assert not listed.truncated
    assert rg_vault_files(tmp_path, "a.c", ["wiki/a.md"], count=True).counts == {"wiki/a.md": 3}


def test_binary_hidden_conflicts_and_symlinks_are_not_searched(tmp_path: Path):
    for name in [".config", "_sources", "node_modules", "sub"]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "a.md").write_text("hit")
    (tmp_path / "sub" / "note.sync-conflict-1.md").write_text("hit")
    (tmp_path / "secret").symlink_to(tmp_path / "_sources", target_is_directory=True)
    (tmp_path / "link").symlink_to(tmp_path / ".config" / "a.md")
    (tmp_path / "null.bin").write_bytes(b"hit\x00")
    (tmp_path / "later.bin").write_bytes(b"hit" + b"a" * 10000 + b"\x00")
    (tmp_path / "empty.bin").touch()
    (tmp_path / "invalid.bin").write_bytes(b"hit\xff")
    report = rg_vault_files(tmp_path, "hit", files_with_matches=True)
    assert report.files == ["sub/a.md"]
    assert not report.truncated
    for path in ["../outside", "/etc/passwd", "sub/../.config", "secret/a.md", "link", "_sources/a.md"]:
        with pytest.raises(ValueError):
            rg_vault_files(tmp_path, "hit", ["sub", path], max_results=1)
    with pytest.raises(FileNotFoundError):
        rg_vault_files(tmp_path, "hit", ["missing"])
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(ValueError, match="file or directory"):
        rg_vault_files(tmp_path, "hit", ["pipe"])


def test_per_file_and_total_line_limits(tmp_path: Path):
    (tmp_path / "a").write_text("a\na\nb\na")
    (tmp_path / "b").write_text("a\na")
    report = rg_vault_files(tmp_path, "^a$", max_per_file=2)
    assert [(m.path, m.line) for m in report.matches] == [("a", 1), ("a", 2), ("b", 1), ("b", 2)]
    assert report.truncated
    assert not rg_vault_files(tmp_path, "a", max_per_file=3, max_results=5).truncated
    limited = rg_vault_files(tmp_path, "a", max_results=3)
    assert limited.truncated and len(limited.matches) == 3
    counts = rg_vault_files(tmp_path, "a", max_per_file=1, count=True)
    assert counts.counts == {"a": 1, "b": 1}
    assert counts.truncated
    few = rg_vault_files(tmp_path, "a", max_results=1, files_with_matches=True)
    assert few.files == ["a"] and few.truncated


def test_input_and_output_byte_limits(tmp_path: Path):
    (tmp_path / "a").write_text("needle")
    (tmp_path / "b").write_text("needle" + ("x" * MAX_FILE_BYTES))
    report = rg_vault_files(tmp_path, "needle", files_with_matches=True)
    assert report.truncated and report.files == ["a"] and report.skipped_large_files == 1
    (tmp_path / "b").write_text("needle" + "é" * (MAX_RESULT_BYTES // 2))
    report = rg_vault_files(tmp_path, "needle")
    assert report.truncated and report.skipped_large_files == 0
    assert [m.path for m in report.matches] == ["a"]


def test_deadline_is_not_a_clean_no_match(tmp_path: Path, monkeypatch):
    (tmp_path / "a").write_text("text")
    times = iter([0.0, 1000.0])
    monkeypatch.setattr("lib.vault_index.vault_rg.monotonic", lambda: next(times))
    assert rg_vault_files(tmp_path, "x").truncated


@pytest.mark.parametrize(
    "options",
    [
        {"pattern": ""},
        {"pattern": "a" * 4097},
        {"pattern": "("},
        {"pattern": r"(x)\1"},
        {"context": -1},
        {"context": 11},
        {"max_results": 0},
        {"max_per_file": 501},
        {"count": True, "files_with_matches": True},
        {"paths": ["a"] * 101},
        {"include": ["x"] * 101},
        {"exclude": ["?" * 4097]},
    ],
)
def test_invalid_search_arguments(tmp_path: Path, options):
    with pytest.raises(ValueError):
        rg_vault_files(tmp_path, **{"pattern": "x", **options})


def test_growth_during_read_is_bounded(tmp_path: Path, monkeypatch):
    (tmp_path / "big").write_text("x" * (MAX_FILE_BYTES + 1))
    (tmp_path / ".small").touch()
    stale = (tmp_path / ".small").stat()
    monkeypatch.setattr("lib.vault_index.vault_rg.os.fstat", lambda fd: stale)
    report = rg_vault_files(tmp_path, "x")
    assert report.truncated and report.skipped_large_files == 1


def test_symlink_replacement_during_search_is_not_followed(tmp_path: Path, monkeypatch):
    target = tmp_path / "folder"
    target.mkdir()
    (target / "visible.md").write_text("ok")
    hidden = tmp_path / ".hidden"
    hidden.mkdir()
    (hidden / "visible.md").write_text("secret")
    real_open = os.open

    def swap(name, flags, **kwargs):
        if name == "folder":
            target.rename(tmp_path / "renamed")
            target.symlink_to(hidden, target_is_directory=True)
        return real_open(name, flags, **kwargs)

    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(OSError):
        rg_vault_files(tmp_path, "secret")
