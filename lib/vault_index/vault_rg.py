"""Line-oriented, unindexed search of visible UTF-8 vault files."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from time import monotonic

from pydantic import BaseModel, Field
from pydantic_core import SchemaError, SchemaValidator, core_schema, to_json

from lib.vault_index.search_budget import search_ttl_seconds
from lib.vault_index.vault_files import open_visible_file, visible_vault_path
from lib.vault_index.vault_listing import (
    matches_globs,
    resolve_vault_root,
    validate_globs,
    visible_entries,
)

# NOTE: docs/MCP.md describes the input and result limits for vault_rg.
MAX_FILE_BYTES = 6 * 1024 * 1024
MAX_RESULT_BYTES = 1024 * 1024


class RgMatch(BaseModel):
    path: str
    line: int
    text: str
    before: list[str]
    after: list[str]


class RgReport(BaseModel):
    """Only the selected result collection is populated."""

    matches: list[RgMatch] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    truncated: bool = False
    skipped_large_files: int = 0


def _compile(pattern: str, fixed_strings: bool, ignore_case: bool) -> SchemaValidator:
    if not 1 <= len(pattern) <= 4096:
        raise ValueError("pattern must contain 1 to 4096 characters")
    expression = re.escape(pattern) if fixed_strings else pattern
    if ignore_case:
        expression = "(?i)" + expression
    # Pydantic's Rust engine performs unanchored regex search without backtracking.
    try:
        return SchemaValidator(core_schema.str_schema(pattern=expression, regex_engine="rust-regex"))
    except SchemaError as exc:
        raise ValueError(f"invalid regex: {exc}") from exc


def _check_time(deadline: float) -> None:
    if monotonic() >= deadline:
        raise TimeoutError("vault text search deadline exceeded")


def _files(
    vault: Path,
    roots: list[Path],
    include: list[str] | None,
    exclude: list[str] | None,
    deadline: float,
) -> Iterator[str]:
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            name = root.relative_to(vault).as_posix()
            if name not in seen and matches_globs(root.name, include, exclude):
                seen.add(name)
                yield name
            continue
        for entry in visible_entries(root, vault, None):
            _check_time(deadline)
            if entry.is_directory or entry.path in seen:
                continue
            if matches_globs((vault / entry.path).relative_to(root).as_posix(), include, exclude):
                seen.add(entry.path)
                yield entry.path


def _lines(vault: Path, name: str, report: RgReport) -> list[str]:
    with open_visible_file(vault, vault / name) as stream:
        if b"\x00" in stream.peek(8192)[:8192]:
            return []
        data = (
            stream.read(MAX_FILE_BYTES + 1) if os.fstat(stream.fileno()).st_size <= MAX_FILE_BYTES else None
        )
    if data is None or len(data) > MAX_FILE_BYTES:
        report.truncated = True
        report.skipped_large_files += 1
        return []
    if b"\x00" in data:
        return []
    try:
        # Match the line numbers emitted by read-text, including CRLF files.
        text = data.decode("utf-8")
        return text.replace("\r\n", "\n").removesuffix("\n").split("\n") if text else []
    except UnicodeDecodeError:
        return []


def _results(
    vault: Path,
    files: Iterator[str],
    matcher: SchemaValidator,
    report: RgReport,
    *,
    context: int,
    files_with_matches: bool,
    count: bool,
    max_per_file: int,
    deadline: float,
) -> Iterator[RgMatch | str | tuple[str, int]]:
    for path in files:
        lines = _lines(vault, path, report)
        hits = 0
        for i, line in enumerate(lines):
            _check_time(deadline)
            if not matcher.isinstance_python(line):
                continue
            if files_with_matches:
                yield path
                break
            if hits == max_per_file:
                report.truncated = True
                break
            hits += 1
            if not count:
                yield RgMatch(
                    path=path,
                    line=i + 1,
                    text=line,
                    before=lines[max(0, i - context) : i],
                    after=lines[i + 1 : i + 1 + context],
                )
        if count and hits:
            yield path, hits


def rg_vault_files(
    vault_root: Path,
    pattern: str,
    paths: list[str] | None = None,
    *,
    fixed_strings: bool = False,
    ignore_case: bool = False,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    context: int = 0,
    files_with_matches: bool = False,
    count: bool = False,
    max_results: int = 100,
    max_per_file: int = 100,
) -> RgReport:
    """Search line by line, using visible paths relative to each selected root."""
    if not 0 <= context <= 10:
        raise ValueError("context must be between 0 and 10")
    if not 1 <= max_results <= 500 or not 1 <= max_per_file <= 500:
        raise ValueError("max_results and max_per_file must be between 1 and 500")
    if count and files_with_matches:
        raise ValueError("count and files_with_matches cannot be combined")
    if paths and len(paths) > 100:
        raise ValueError("at most 100 paths are allowed")
    validate_globs(include, exclude)
    deadline = monotonic() + max(1, search_ttl_seconds())
    matcher = _compile(pattern, fixed_strings, ignore_case)
    vault = resolve_vault_root(vault_root)
    # Reject *all* invalid roots even if an earlier root fills the result page.
    roots = [vault / visible_vault_path(vault, path, allow_root=True) for path in paths or ["."]]
    for root in roots:
        mode = root.stat().st_mode
        if not stat.S_ISDIR(mode) and not stat.S_ISREG(mode):
            raise ValueError("path must be a file or directory")
    report = RgReport()
    files = _files(vault, roots, include, exclude, deadline)
    results = _results(
        vault,
        files,
        matcher,
        report,
        context=context,
        files_with_matches=files_with_matches,
        count=count,
        max_per_file=max_per_file,
        deadline=deadline,
    )
    remaining = MAX_RESULT_BYTES - 128  # Reserve the report envelope, including skip counters.
    try:
        for number, item in enumerate(results):
            remaining -= len(to_json(item)) + 1
            if number >= max_results or remaining < 0:
                report.truncated = True
                break
            if isinstance(item, RgMatch):
                report.matches.append(item)
            elif isinstance(item, str):
                report.files.append(item)
            else:
                report.counts[item[0]] = item[1]
    except TimeoutError:
        report.truncated = True
    return report
