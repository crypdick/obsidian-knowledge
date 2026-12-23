"""Bounded discovery of visible vault directories and files."""

from __future__ import annotations

import stat
from collections.abc import Iterator
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from vault_visibility import VISIBLE_EXCLUDED_NAMES as VISIBLE_EXCLUDED_NAMES
from vault_visibility import visible_name as visible_name

from lib.vault_index.vault_files import visible_vault_path


class ListingEntry(BaseModel):
    """One vault-relative directory or regular file."""

    path: str
    name: str
    is_directory: bool
    size_bytes: int | None
    mtime_ms: int


class ListingReport(BaseModel):
    """A bounded page and the next matching-entry offset, when available."""

    entries: list[ListingEntry]
    next_offset: int | None


def visible_entries(directory: Path, vault: Path, remaining_depth: int | None) -> Iterator[ListingEntry]:
    # Sorting retains one directory at a time; pagination never materializes the whole vault.
    for child in sorted(directory.iterdir()):
        if not visible_name(child.name):
            continue
        info = child.lstat()
        is_directory = stat.S_ISDIR(info.st_mode)
        if not is_directory and not stat.S_ISREG(info.st_mode):
            continue
        yield ListingEntry(
            path=child.relative_to(vault).as_posix(),
            name=child.name,
            is_directory=is_directory,
            size_bytes=None if is_directory else info.st_size,
            mtime_ms=info.st_mtime_ns // 1_000_000,
        )
        if is_directory and (remaining_depth is None or remaining_depth > 1):
            yield from visible_entries(child, vault, None if remaining_depth is None else remaining_depth - 1)


def resolve_vault_root(vault_root: Path) -> Path:
    try:
        vault = vault_root.expanduser().resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"vault does not exist: {vault_root}") from exc
    if not vault.is_dir():
        raise ValueError(f"vault is not a directory: {vault}")
    return vault


def validate_globs(include: list[str] | None, exclude: list[str] | None) -> None:
    for group in (include, exclude):
        if group and (len(group) > 100 or any(len(glob) > 4096 for glob in group)):
            raise ValueError("each filter accepts up to 100 globs of at most 4096 characters")


def matches_globs(
    path: str, include: list[str] | None, exclude: list[str] | None, pattern: str | None = None
) -> bool:
    """Any include matches; exclusions always take precedence."""
    return (
        (pattern is None or fnmatchcase(path, pattern))
        and (not include or any(fnmatchcase(path, glob) for glob in include))
        and not any(fnmatchcase(path, glob) for glob in exclude or ())
    )


def list_vault_files(
    vault_root: Path,
    relative_path: Path = Path("."),
    *,
    recursive: bool = False,
    depth: int = 3,
    pattern: str | None = None,
    entry_type: Literal["file", "directory"] | None = None,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    limit: int = 100,
    offset: int = 0,
) -> ListingReport:
    """List visible entries in deterministic depth-first order without following symlinks.

    Depth counts immediate children as level one; nonrecursive listings always use
    one level. Pattern uses case-sensitive ``fnmatch`` against paths relative to
    the requested directory: ``*`` also matches ``/``. Filtering never prunes
    directories. Offsets count matching entries; concurrent vault changes can
    shift pages.
    """
    # NOTE: docs/MCP.md documents these discovery bounds and exclusions.
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    if offset < 0:
        raise ValueError("offset must be nonnegative")
    if not 1 <= depth <= 10:
        raise ValueError("depth must be between 1 and 10")
    validate_globs(include, exclude)
    vault = resolve_vault_root(vault_root)
    directory = vault / visible_vault_path(vault, relative_path.as_posix(), allow_root=True)
    if not stat.S_ISDIR(directory.stat().st_mode):
        raise NotADirectoryError(f"not a vault directory: {relative_path}")
    candidates = visible_entries(directory, vault, depth if recursive else 1)
    matching = (
        entry
        for entry in candidates
        if entry_type is None or entry.is_directory == (entry_type == "directory")
        if matches_globs(Path(entry.path).relative_to(relative_path).as_posix(), include, exclude, pattern)
    )
    page = list(islice(matching, offset, offset + limit + 1))
    return ListingReport(
        entries=page[:limit],
        next_offset=offset + limit if len(page) > limit else None,
    )
