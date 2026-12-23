"""Bounded windows, paths and metadata without an Obsidian installation."""

import hashlib
import os

import pytest
from pydantic import ValidationError

from lib.vault_index import vault_inspect
from lib.vault_index.vault_files import open_visible_file
from lib.vault_index.vault_inspect import read_vault_text, stat_vault_paths


def test_no_follow_open_rejects_special_and_invisible_files(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    for name in [".private", "../sibling", "pipe"]:
        with pytest.raises(ValueError), open_visible_file(tmp_path, tmp_path / name):
            pytest.fail("invisible or special file reached caller")


def test_stat_returns_ordered_metadata_and_safe_errors(tmp_path):
    note = tmp_path / "one.md"
    note.write_bytes(b"a\r\nb")
    (tmp_path / "alias").symlink_to(note)
    (tmp_path / ".private").write_text("hidden")
    os.mkfifo(tmp_path / "pipe")
    paths = ["one.md", ".", "missing", "alias", ".private", "../outside", str(note), "pipe"]
    items = stat_vault_paths(tmp_path, paths, sha256=True).entries
    assert [entry.path for entry in items] == paths
    assert [entry.kind for entry in items] == ["file", "directory", "missing", *(["error"] * 5)]
    assert items[0].size_bytes == 4
    assert items[0].mtime_ms == note.stat().st_mtime_ns // 1_000_000
    assert items[0].sha256 == hashlib.sha256(note.read_bytes()).hexdigest()
    assert all(item.sha256 is None for item in items[1:])
    assert stat_vault_paths(tmp_path, ["one.md"]).entries[0].sha256 is None
    assert all(item.error == "ValueError" for item in items[3:])


@pytest.mark.parametrize("paths", [[], ["a"] * 21])
def test_batch_size_is_bounded(tmp_path, paths):
    with pytest.raises(ValidationError):
        read_vault_text(tmp_path, paths)
    with pytest.raises(ValidationError):
        stat_vault_paths(tmp_path, paths)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start_line": 0},
        {"start_line": 2, "end_line": 1},
        {"tail": 0},
        {"tail": 1001},
        {"tail": 2, "start_line": 1},
        {"tail": 2, "end_line": 3},
    ],
)
def test_invalid_window(tmp_path, kwargs):
    with pytest.raises(ValueError):
        read_vault_text(tmp_path, ["a"], **kwargs)


def test_read_text_mixed_results(tmp_path):
    (tmp_path / "a").write_bytes("a\r\nβ\r\nlast".encode())
    (tmp_path / "empty").touch()
    (tmp_path / "binary").write_bytes(b"\x00")
    (tmp_path / "bad-utf8").write_bytes(b"\xff")
    (tmp_path / "link").symlink_to(tmp_path / "a")
    paths = ["missing", "a", "empty", "binary", "bad-utf8", "link", "../x", ".", "a"]
    entries = read_vault_text(tmp_path, paths, start_line=1, end_line=2).entries
    assert [e.path for e in entries] == paths
    assert [e.error for e in entries] == [
        "FileNotFoundError",
        None,
        None,
        "binary file",
        "UnicodeDecodeError",
        "ValueError",
        "ValueError",
        "not a regular file",
        None,
    ]
    assert entries[1] == entries[-1]
    assert entries[1].text == "a\r\nβ\r\n"
    assert entries[1].start_line == 1 and entries[1].next_line == 3 and entries[1].truncated
    assert not entries[2].text and not entries[2].truncated and entries[2].start_line is None
    last = read_vault_text(tmp_path, ["a"], start_line=3, end_line=3).entries[0]
    assert last.start_line == 3 and last.next_line is None and last.text == "last"
    assert read_vault_text(tmp_path, ["a"], tail=1).entries == [last]
    whole = read_vault_text(tmp_path, ["a"]).entries[0]
    assert whole.text == "a\r\nβ\r\nlast" and not whole.truncated


def test_read_text_budgets_can_resume_on_line_boundaries(tmp_path, monkeypatch):
    path = tmp_path / "a"
    path.write_text("one\ntwo\nthree")
    monkeypatch.setattr(vault_inspect, "MAX_WINDOW_BYTES", 7)
    first = read_vault_text(tmp_path, ["a"]).entries[0]
    assert first.next_line == 2 and first.text == "one\n"
    tail = read_vault_text(tmp_path, ["a"], tail=3).entries[0]
    assert tail.start_line == 3 and tail.truncated and tail.text == "three"
    path.write_text("a" * 8)
    assert "limit" in read_vault_text(tmp_path, ["a"]).entries[0].error
    monkeypatch.setattr(vault_inspect, "MAX_SCAN_BYTES", 10)
    path.write_text("x\n" * 6)
    assert "limit" in read_vault_text(tmp_path, ["a"], tail=1).entries[0].error
