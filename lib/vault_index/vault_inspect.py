"""Inspect exact visible paths without the app, the search index, or a whole-file download."""

from __future__ import annotations

import hashlib
import stat
from collections import deque
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

from lib.vault_index.vault_files import open_visible_file, visible_vault_path

# NOTE: docs/MCP.md describes per-path budgets and continuation semantics.
BatchPaths = Annotated[list[str], Field(min_length=1, max_length=20)]
_BATCH = TypeAdapter(BatchPaths)
MAX_LINES = 1000
MAX_WINDOW_BYTES = 128 * 1024
MAX_SCAN_BYTES = 16 * 1024 * 1024


class PathInfo(BaseModel):
    path: str
    kind: Literal["file", "directory", "missing", "error"]
    size_bytes: int | None = None
    mtime_ms: int | None = None
    sha256: str | None = None
    error: str | None = None


class StatReport(BaseModel):
    entries: list[PathInfo]


def _target(vault: Path, path: str) -> Path:
    return vault / visible_vault_path(vault, path, allow_root=True)


def _stat(vault: Path, path: str, sha256: bool) -> PathInfo:
    try:
        target = _target(vault, path)
        info = target.stat()
        modified = info.st_mtime_ns // 1_000_000
        if stat.S_ISDIR(info.st_mode):
            return PathInfo(path=path, kind="directory", mtime_ms=modified)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file or directory")
        digest = None
        if sha256:
            with open_visible_file(vault, target) as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
        return PathInfo(
            path=path,
            kind="file",
            size_bytes=info.st_size,
            mtime_ms=modified,
            sha256=digest,
        )
    except FileNotFoundError:
        return PathInfo(path=path, kind="missing")
    except (OSError, ValueError, RuntimeError) as exc:
        # Never include OS exception text with the host's absolute vault location.
        return PathInfo(path=path, kind="error", error=type(exc).__name__)


def stat_vault_paths(vault: Path, paths: BatchPaths, *, sha256: bool = False) -> StatReport:
    return StatReport(entries=[_stat(vault, path, sha256) for path in _BATCH.validate_python(paths)])


class TextWindow(BaseModel):
    path: str
    text: str = ""
    start_line: int | None = None
    next_line: int | None = None
    truncated: bool = False
    error: str | None = None


class TextReport(BaseModel):
    entries: list[TextWindow]


def _window(vault: Path, target: Path, path: str, start: int, end: int, tail: int | None) -> TextWindow:
    if not stat.S_ISREG(target.stat().st_mode):
        return TextWindow(path=path, error="not a regular file")
    lines: deque[bytes] = deque()
    size = 0
    scanned = 0
    number = 0
    next_line = None
    with open_visible_file(vault, target) as stream:
        while raw := stream.readline(MAX_WINDOW_BYTES + 1):
            scanned += len(raw)
            if len(raw) > MAX_WINDOW_BYTES or scanned > MAX_SCAN_BYTES:
                return TextWindow(path=path, error="line or scan byte limit exceeded")
            if b"\0" in raw:
                return TextWindow(path=path, error="binary file")
            number += 1
            if number < start:
                continue
            if tail is not None:
                while len(lines) >= tail or size + len(raw) > MAX_WINDOW_BYTES:
                    size -= len(lines.popleft())
            elif size + len(raw) > MAX_WINDOW_BYTES:
                next_line = number
                number -= 1
                break
            lines.append(raw)
            size += len(raw)
            if tail is None and number == end:
                if stream.peek(1):
                    next_line = number + 1
                break
    return TextWindow(
        path=path,
        text=b"".join(lines).decode("utf-8"),
        start_line=number - len(lines) + 1 if lines else None,
        next_line=next_line,
        truncated=next_line is not None or number > len(lines),
    )


def read_vault_text(
    vault: Path,
    paths: BatchPaths,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    tail: int | None = None,
) -> TextReport:
    """Return ordered, independently recoverable UTF-8 windows. Preserve LF and CRLF."""
    if tail is not None and (start_line is not None or end_line is not None or not 1 <= tail <= MAX_LINES):
        raise ValueError(f"tail must be 1..{MAX_LINES} and cannot be combined with a line range")
    start = 1 if start_line is None else start_line
    if start < 1 or (end_line is not None and end_line < start):
        raise ValueError("lines must be a positive, increasing range")
    end = min(start + MAX_LINES - 1, end_line or start + MAX_LINES - 1)
    entries = []
    for path in _BATCH.validate_python(paths):
        try:
            entries.append(_window(vault, _target(vault, path), path, start, end, tail))
        except (OSError, ValueError, RuntimeError) as exc:
            entries.append(TextWindow(path=path, error=type(exc).__name__))
    return TextReport(entries=entries)
