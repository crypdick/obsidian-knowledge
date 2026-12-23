"""Verified replacements, atomic edit groups and visible path operations."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from pathlib import Path

import pytest

from lib.vault_index.vault_files import (
    VaultEdit,
    copy_vault_file,
    file_sha256,
    make_vault_directory,
    patch_vault_file,
    visible_vault_path,
    write_vault_file,
)


def test_guarded_write_requires_existing_baseline_and_replace(tmp_path: Path) -> None:
    digest = hashlib.sha256(b"before").hexdigest()
    path = Path("nested/file")
    with pytest.raises(ValueError, match="requires replace"):
        write_vault_file(tmp_path, path, b"after", expected_sha256=digest)
    with pytest.raises(FileNotFoundError):
        write_vault_file(tmp_path, path, b"after", replace=True, expected_sha256=digest)
    assert not (tmp_path / "nested").exists()

    file = write_vault_file(tmp_path, path, b"before")
    assert file_sha256(file) == digest
    with pytest.raises(ValueError, match="SHA-256"):
        write_vault_file(tmp_path, path, b"after", replace=True, expected_sha256="f" * 64)
    assert file.read_bytes() == b"before"
    write_vault_file(tmp_path, path, b"after", replace=True, expected_sha256=digest)
    assert file.read_bytes() == b"after"
    with pytest.raises(ValueError, match="changed since it was read"):
        write_vault_file(
            tmp_path, path, b"another", replace=True, expected_content=b"before", expected_sha256=digest
        )
    assert file.read_bytes() == b"after"


def test_guarded_write_rechecks_before_replacing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = Path("ledger.json")
    target = tmp_path / path
    target.write_bytes(b"{}")
    digest = file_sha256(target)
    read = Path.read_bytes

    def concurrent_edit(source: Path) -> bytes:
        if source.suffix == ".tmp":
            target.write_bytes(b'{"external":true}')
        return read(source)

    monkeypatch.setattr(Path, "read_bytes", concurrent_edit)
    with pytest.raises(ValueError, match="changed since it was read"):
        write_vault_file(tmp_path, path, b'{"mine":true}', replace=True, expected_sha256=digest)
    assert target.read_bytes() == b'{"external":true}'
    assert list(tmp_path.iterdir()) == [target]


def test_patch_uses_original_offsets_and_one_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path("note.md")
    target = tmp_path / path
    target.write_bytes("café\r\nAABBCC\r\n".encode())
    edits = [
        VaultEdit(old_str="CC", new_str="AA"),
        VaultEdit(old_str="BB", new_str=""),
        VaultEdit(old_str="AA", new_str="BB longer"),
    ]
    replace = os.replace
    published = []

    def record(source: Path, destination: Path) -> None:
        published.append(source.read_bytes())
        replace(source, destination)

    monkeypatch.setattr(os, "replace", record)
    baseline = file_sha256(target)
    patch_vault_file(tmp_path, path, edits=edits, expected_sha256=baseline)
    assert published == [target.read_bytes()] == ["café\r\nBB longerAA\r\n".encode()]
    with pytest.raises(ValueError, match="SHA-256"):
        patch_vault_file(tmp_path, path, edits=edits, expected_sha256=baseline)
    assert published == [target.read_bytes()]


@pytest.mark.parametrize(
    ("old", "reason"),
    [("ab", "overlap"), ("bc", "overlap"), ("absent", "exactly once"), ("a", "exactly once")],
)
def test_patch_rejects_invalid_group_without_publishing(tmp_path: Path, old: str, reason: str) -> None:
    target = tmp_path / "note.md"
    target.write_bytes(b"abc a")
    edits = [VaultEdit(old_str="ab", new_str="absent"), VaultEdit(old_str=old, new_str="replaced")]
    with pytest.raises(ValueError, match=reason):
        patch_vault_file(tmp_path, Path("note.md"), edits=edits)
    assert target.read_bytes() == b"abc a"
    assert list(tmp_path.iterdir()) == [target]


def test_patch_requires_exactly_one_form(tmp_path: Path) -> None:
    path = Path("note.md")
    edits = [VaultEdit(old_str="old", new_str="new")]
    with pytest.raises(ValueError, match="both old_str and new_str"):
        patch_vault_file(tmp_path, path, "old")
    with pytest.raises(ValueError, match="nonempty"):
        patch_vault_file(tmp_path, path, edits=[])
    with pytest.raises(ValueError, match="without old_str or new_str"):
        patch_vault_file(tmp_path, path, "old", "new", edits=edits)
    with pytest.raises(ValueError, match="old_str"):
        VaultEdit(old_str="", new_str="oops")


@pytest.mark.parametrize("content", [b"raw text\r\n", b"\0\xff", b""])
def test_copy_is_exact_independent_and_never_initialized(tmp_path: Path, content: bytes) -> None:
    config = Path(os.environ["OBSIDIAN_KNOWLEDGE_CONFIG"])
    config.write_text("note_creation:\n  template: nonexistent.md\n")
    source = tmp_path / "source"
    source.write_bytes(content)
    source.chmod(0o600)
    path = Path("nested/copy.md")
    target = copy_vault_file(tmp_path, Path("source"), path)
    assert target == tmp_path / path
    assert target.read_bytes() == content
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    source.write_bytes(b"updated")
    with pytest.raises(FileExistsError, match="destination already exists"):
        copy_vault_file(tmp_path, Path("source"), path)
    assert target.read_bytes() == content


def test_copy_rejects_changed_source_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "source").write_bytes(b"first")

    def changed(_source, stream):
        stream.write(b"different")

    monkeypatch.setattr(shutil, "copyfileobj", changed)
    with pytest.raises(OSError, match="temporary write verification failed"):
        copy_vault_file(tmp_path, Path("source"), Path("destination"))
    assert list(tmp_path.iterdir()) == [tmp_path / "source"]


def test_copy_never_overwrites_concurrent_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "source").write_bytes(b"first")
    target = tmp_path / "destination"
    link = os.link

    def create_first(source: Path, destination: Path) -> None:
        destination.write_bytes(b"winner")
        link(source, destination)

    monkeypatch.setattr(os, "link", create_first)
    with pytest.raises(FileExistsError):
        copy_vault_file(tmp_path, Path("source"), Path("destination"))
    assert target.read_bytes() == b"winner"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["destination", "source"]


def test_mkdir_is_idempotent_and_copy_requires_regular_file(tmp_path: Path) -> None:
    path = Path("nested/folder")
    target = make_vault_directory(tmp_path, path)
    assert target.is_dir() and target == tmp_path / path
    assert make_vault_directory(tmp_path, path) == target
    with pytest.raises(FileNotFoundError):
        copy_vault_file(tmp_path, path, Path("copy"))
    (tmp_path / "file").touch()
    with pytest.raises(FileExistsError):
        make_vault_directory(tmp_path, Path("file"))
    assert not (tmp_path / "copy").exists()
    assert visible_vault_path(tmp_path, ".", allow_root=True) == ""


@pytest.mark.parametrize("path", ["../other", ".hidden/path", "_sources/path", "symlink/child", "/outside"])
def test_visible_mutations_reject_both_unsafe_ends(tmp_path: Path, path: str) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"data")
    (tmp_path / "symlink").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        make_vault_directory(tmp_path, Path(path))
    with pytest.raises(ValueError):
        copy_vault_file(tmp_path, Path("source"), Path(path))
    with pytest.raises(ValueError):
        copy_vault_file(tmp_path, Path(path), Path("copy"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source", "symlink"]


def test_misplaced_utility_rejected_before_creating_parents(tmp_path: Path) -> None:
    (tmp_path / "source").touch()
    path = Path("wiki/Utility/new")
    with pytest.raises(ValueError, match="Utility paths must be vault-relative"):
        make_vault_directory(tmp_path, path)
    with pytest.raises(ValueError, match="Utility paths must be vault-relative"):
        copy_vault_file(tmp_path, Path("source"), path)
    assert not (tmp_path / "wiki").exists()
