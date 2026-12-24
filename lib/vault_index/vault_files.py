"""Constrained, durable filesystem I/O for configured Obsidian vaults."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from io import BufferedReader
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from vault_visibility import visible_name

from lib.vault_index.note_creation import initialize_note

ExpectedDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def resolve_vault_file(vault_root: Path, relative_path: Path) -> Path:
    """Resolve one vault-relative path without allowing namespace escape."""
    try:
        vault = vault_root.expanduser().resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"vault does not exist: {vault_root}") from exc
    if not vault.is_dir():
        raise ValueError(f"vault is not a directory: {vault}")
    if relative_path.is_absolute():
        raise ValueError(f"path must be vault-relative: {relative_path}")

    target = (vault / relative_path).resolve()
    try:
        target.relative_to(vault)
    except ValueError as exc:
        raise ValueError(f"path resolves outside the vault: {relative_path}") from exc
    if target == vault:
        raise ValueError("path must name a file inside the vault")
    return target


def visible_vault_path(vault: Path, value: str, *, allow_root: bool = False) -> str:
    if allow_root and value in {"", "."}:
        return ""
    relative = Path(value)
    if any(not visible_name(part) for part in relative.parts):
        raise ValueError("path must name a visible vault entry")
    target = resolve_vault_file(vault, relative)
    current = vault
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("symlink paths are not supported")
    return target.relative_to(vault).as_posix()


def read_vault_file(vault_root: Path, relative_path: Path, *, max_bytes: int | None = None) -> bytes:
    """Read exact bytes from a confined vault path."""
    target = resolve_vault_file(vault_root, relative_path)
    if not target.is_file():
        raise FileNotFoundError(f"vault file does not exist: {relative_path}")
    if max_bytes is None:
        return target.read_bytes()
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    with target.open("rb") as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError(f"vault file exceeds {max_bytes} byte download limit: {relative_path}")
    return content


@contextmanager
def open_visible_file(vault: Path, target: Path) -> Iterator[BufferedReader]:
    """Pin each path component on open: sync may introduce symlinks after discovery."""
    relative = target.relative_to(vault)
    if not relative.parts or any(not visible_name(part) for part in relative.parts):
        raise ValueError("path must name a visible vault file")
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(vault, flags)
        stack.callback(os.close, parent)
        for part in relative.parts[:-1]:
            parent = os.open(part, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open(relative.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with open(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("not a regular file")
            yield stream


def file_sha256(path: Path) -> str:
    """Digest a regular file without materializing it in memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check_digest(relative_path: Path, content: bytes, expected_sha256: str) -> None:
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError(f"vault file SHA-256 does not match expected_sha256: {relative_path}")


def _destination(vault: Path, relative_path: Path, *, visible: bool = False) -> Path:
    target = (
        vault / visible_vault_path(vault, str(relative_path))
        if visible
        else resolve_vault_file(vault, relative_path)
    )
    # NOTE: Utility is a vault-root zone; see docs/configuration.md, Shared preferences and host locations.
    if target.relative_to(vault).parts[:2] == ("wiki", "Utility"):
        raise ValueError("Utility paths must be vault-relative: use Utility/... instead of wiki/Utility/...")
    return target


def make_vault_directory(vault_root: Path, relative_path: Path) -> Path:
    """Create a visible directory and missing parents, like mkdir -p."""
    vault = vault_root.expanduser().resolve()
    target = _destination(vault, relative_path, visible=True)
    target.mkdir(parents=True, exist_ok=True)
    return target


def copy_vault_file(vault_root: Path, from_path: Path, to_path: Path) -> Path:
    """Copy a visible regular file without overwriting, templating or following symlinks."""
    vault = vault_root.expanduser().resolve()
    source = vault / visible_vault_path(vault, str(from_path))
    target = _destination(vault, to_path, visible=True)
    if not source.is_file():
        raise FileNotFoundError(f"vault file does not exist: {from_path}")
    if target.exists():
        raise FileExistsError(f"destination already exists: {to_path}")
    return _publish(vault, target, source, replace=False, expected_content=None)


def write_vault_file(
    vault_root: Path,
    relative_path: Path,
    content: bytes,
    *,
    replace: bool = False,
    allow_blank_note: bool = False,
    expected_content: bytes | None = None,
    expected_sha256: str | None = None,
) -> Path:
    """Initialize new-note metadata, then atomically write, fsync, and verify bytes."""
    # NOTE: docs/MCP.md, vault_write: explicit blank bodies cannot truncate an existing note.
    if not content.strip() and (not allow_blank_note or replace or relative_path.suffix.lower() != ".md"):
        raise ValueError("refusing to write empty vault content")

    if expected_sha256 is not None:
        if not replace:
            raise ValueError("expected_sha256 requires replace=true")
        if expected_content is None:
            expected_content = read_vault_file(vault_root, relative_path)
        _check_digest(relative_path, expected_content, expected_sha256)

    vault = vault_root.expanduser().resolve()
    target = _destination(vault, relative_path)
    if target.exists() and not replace:
        raise FileExistsError(f"vault file already exists; pass --replace to overwrite: {relative_path}")

    if not target.exists():
        content = initialize_note(vault, target.relative_to(vault), content)
    return _publish(vault, target, content, replace=replace, expected_content=expected_content)


def _publish(
    vault: Path,
    target: Path,
    content: bytes | Path,
    *,
    replace: bool,
    expected_content: bytes | None,
) -> Path:
    """Publish supplied bytes or stream a validated in-vault copy source."""
    relative_path = target.relative_to(vault)
    target.parent.mkdir(parents=True, exist_ok=True)
    target = _destination(vault, relative_path, visible=isinstance(content, Path))
    original_stat = target.stat() if replace and target.exists() else None
    mode = stat.S_IMODE(original_stat.st_mode) if original_stat is not None else 0o644
    if isinstance(content, Path):
        mode = content.stat().st_mode & 0o666
        with open_visible_file(vault, content) as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()

    def verified(path: Path) -> bool:
        return file_sha256(path) == digest if isinstance(content, Path) else path.read_bytes() == content

    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temp = Path(temp_name)
    try:
        # NOTE: docs/MCP.md, vault_write: retain existing access ownership before publication.
        if original_stat is not None:
            os.fchown(fd, original_stat.st_uid, original_stat.st_gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            if isinstance(content, Path):
                with open_visible_file(vault, content) as source:
                    shutil.copyfileobj(source, stream)
            else:
                stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if not verified(temp):
            raise OSError(f"temporary write verification failed: {relative_path}")

        # NOTE: detects edits before replacement, without an external-process atomic CAS.
        if expected_content is not None and target.read_bytes() != expected_content:
            raise ValueError(f"vault file changed since it was read: {relative_path}")
        if replace:
            os.replace(temp, target)
        else:
            os.link(temp, target)
            temp.unlink()

        directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        if not verified(target):
            raise OSError(f"final filesystem verification failed: {relative_path}")
        return target
    finally:
        if fd >= 0:
            os.close(fd)
        temp.unlink(missing_ok=True)


def append_vault_file(vault_root: Path, relative_path: Path, content: str, *, inline: bool = False) -> Path:
    """Append literal UTF-8 content to an existing file through the verified writer."""
    if not content:
        raise ValueError("append content must not be empty")
    baseline = read_vault_file(vault_root, relative_path)
    combined = baseline + (b"" if inline else b"\n") + content.encode("utf-8")
    return write_vault_file(vault_root, relative_path, combined, replace=True, expected_content=baseline)


class VaultEdit(BaseModel):
    """An exact replacement evaluated against the original UTF-8 text."""

    model_config = ConfigDict(extra="forbid")
    old_str: str = Field(min_length=1)
    new_str: str


def _apply_edits(text: str, edits: list[VaultEdit]) -> bytes:
    spans: list[tuple[int, int, str]] = []
    for edit in edits:
        start = text.find(edit.old_str)
        if start < 0 or text.find(edit.old_str, start + 1) >= 0:
            raise ValueError("old_str must occur exactly once in the vault file")
        spans.append((start, start + len(edit.old_str), edit.new_str))

    parts: list[str] = []
    cursor = 0
    for start, end, replacement in sorted(spans):
        if start < cursor:
            raise ValueError("patch edits overlap in the vault file")
        parts.extend((text[cursor:start], replacement))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts).encode("utf-8")


def patch_vault_file(
    vault_root: Path,
    relative_path: Path,
    old_str: str | None = None,
    new_str: str | None = None,
    *,
    expected_sha256: str | None = None,
    edits: list[VaultEdit] | None = None,
) -> Path:
    """Replace one or more unique, disjoint matches in a single verified write."""
    if edits is None:
        if old_str is None or new_str is None:
            raise ValueError("provide both old_str and new_str, or a list of edits")
        if not old_str:
            raise ValueError("old_str must not be empty")
        edits = [VaultEdit(old_str=old_str, new_str=new_str)]
    elif not edits or old_str is not None or new_str is not None:
        raise ValueError("provide a nonempty list of edits without old_str or new_str")

    baseline = read_vault_file(vault_root, relative_path)
    if expected_sha256 is not None:
        _check_digest(relative_path, baseline, expected_sha256)
    content = _apply_edits(baseline.decode("utf-8"), edits)
    return write_vault_file(vault_root, relative_path, content, replace=True, expected_content=baseline)
