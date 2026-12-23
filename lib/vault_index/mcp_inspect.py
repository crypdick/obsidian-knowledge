"""Read-only vault filesystem tools, independent of app and index availability."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from lib.vault_index.vault_inspect import (
    MAX_LINES,
    BatchPaths,
    StatReport,
    TextReport,
    read_vault_text,
    stat_vault_paths,
)
from lib.vault_index.vault_listing import ListingReport, list_vault_files
from lib.vault_index.vault_rg import RgReport, rg_vault_files


def register_inspection_tools(server: FastMCP, vault: Path) -> None:
    readonly = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @server.tool(annotations=readonly)
    async def vault_list(
        path: str = "",
        recursive: bool = False,
        depth: Annotated[int, Field(ge=1, le=10)] = 3,
        pattern: str | None = None,
        entry_type: Literal["file", "directory"] | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 100,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> ListingReport:
        """List visible vault entries in sorted depth-first order; offset pages through matching entries."""
        return await asyncio.to_thread(
            list_vault_files,
            vault,
            Path(path),
            recursive=recursive,
            depth=depth,
            pattern=pattern,
            entry_type=entry_type,
            include=include,
            exclude=exclude,
            limit=limit,
            offset=offset,
        )

    @server.tool(annotations=readonly)
    async def vault_stat(paths: BatchPaths, sha256: bool = False) -> StatReport:
        """Inspect visible files and directories in order; request SHA-256 for guarded replacements."""
        return await asyncio.to_thread(stat_vault_paths, vault, paths, sha256=sha256)

    @server.tool(annotations=readonly)
    async def vault_read_text(
        paths: BatchPaths,
        start_line: Annotated[int, Field(ge=1)] | None = None,
        end_line: Annotated[int, Field(ge=1)] | None = None,
        tail: Annotated[int, Field(ge=1, le=MAX_LINES)] | None = None,
    ) -> TextReport:
        """Read visible UTF-8 files in order, with one-based inclusive line ranges or tail. Resume at next_line."""
        return await asyncio.to_thread(
            read_vault_text, vault, paths, start_line=start_line, end_line=end_line, tail=tail
        )

    @server.tool(annotations=readonly)
    async def vault_rg(
        pattern: Annotated[str, Field(min_length=1, max_length=4096)],
        paths: Annotated[list[str], Field(max_length=100)] | None = None,
        fixed_strings: bool = False,
        ignore_case: bool = False,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        context: Annotated[int, Field(ge=0, le=10)] = 0,
        files_with_matches: bool = False,
        count: bool = False,
        max_results: Annotated[int, Field(ge=1, le=500)] = 100,
        max_per_file: Annotated[int, Field(ge=1, le=500)] = 100,
    ) -> RgReport:
        """Search visible text files directly with Rust regex or fixed strings. Check truncation before inferring absence."""
        return await asyncio.to_thread(
            rg_vault_files,
            vault,
            pattern,
            paths,
            fixed_strings=fixed_strings,
            ignore_case=ignore_case,
            include=include,
            exclude=exclude,
            context=context,
            files_with_matches=files_with_matches,
            count=count,
            max_results=max_results,
            max_per_file=max_per_file,
        )
